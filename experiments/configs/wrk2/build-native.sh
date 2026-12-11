#!/usr/bin/env bash
# Purpose: build the campaign's native x86-64 wrk2 on the Linux measurement
# host, from the same source pin as the Dockerfile, and print its SHA-256 for
# the environment manifest.
#
# Why a fix is needed (bring-up-log.md, 26/09/2026): wrk2's Makefile has its
# bundled LuaJIT 2.0 write the embedded wrk.lua bootstrap straight to an ELF
# object. Modern binutils rejects that object's string table ("string table
# [3] is corrupt"), links anyway, and the resulting binary panics on every run
# with "PANIC: unprotected error in call to Lua API (attempt to index a nil
# value)" -- even a plain GET, before any script runs. The fix emits the
# bytecode as C and compiles it, as maintained wrk does. Verified on the
# measurement host: plain GET and the thesis cloudevent.lua both run, with
# zero status and socket errors.
#
# Usage: build-native.sh [install-path]   (default: ./wrk2 in a temp dir; pass
# /usr/local/bin/wrk2 to install, as root)
set -euo pipefail

WRK2_COMMIT=44a94c17d8e6a0bac8559b53da76848e430cb7a7
install_path="${1:-}"
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT

git clone -q https://github.com/giltene/wrk2.git "${work}/wrk2"
cd "${work}/wrk2"
git checkout -q "${WRK2_COMMIT}"

python3 - <<'PYEOF'
from pathlib import Path
p = Path("Makefile"); s = p.read_text()
old = """$(ODIR)/bytecode.o: src/wrk.lua
\t@echo LUAJIT $<
\t@$(SHELL) -c 'cd $(LDIR) && ./luajit -b $(CURDIR)/$< $(CURDIR)/$@'
"""
# The .c target needs the bundled luajit built first: only $(OBJ) carried that
# dependency, so under make -j the rule raced the LuaJIT build.
new = """$(ODIR)/bytecode.c: src/wrk.lua $(LDIR)/libluajit.a | $(ODIR)
\t@echo LUAJIT $<
\t@$(SHELL) -c 'cd $(LDIR) && ./luajit -b -n wrk $(CURDIR)/$< $(CURDIR)/$@'

$(ODIR)/bytecode.o: $(ODIR)/bytecode.c
\t@echo CC $<
\t@$(CC) $(CFLAGS) -c -o $@ $<
"""
if s.count(old) != 1:
    raise SystemExit("wrk2 Makefile bytecode rule not found; the source pin changed?")
p.write_text(s.replace(old, new))
PYEOF

make -j"$(nproc)" >"${work}/make.log" 2>&1 || { tail -20 "${work}/make.log" >&2; exit 1; }
if grep -qi "corrupt" "${work}/make.log"; then
  echo "error: linker still reports a corrupt object; not installing" >&2
  exit 1
fi

# Smoke test: wrk2 must at least start its Lua bootstrap without panicking.
if ./wrk -t1 -c1 -d1s -R1 http://127.0.0.1:9/ 2>&1 | grep -q PANIC; then
  echo "error: built wrk2 still panics in its Lua bootstrap" >&2
  exit 1
fi

if [[ -n "${install_path}" ]]; then
  install -m 755 wrk "${install_path}"
  echo "installed ${install_path}"
  sha256sum "${install_path}"
else
  cp wrk "${OLDPWD}/wrk2"
  sha256sum "${OLDPWD}/wrk2"
fi
