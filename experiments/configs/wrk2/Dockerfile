# Mac functional checks can build the pinned x86-64 wrk2 in Docker. The
# controlled campaign uses a native binary on its Linux host instead.
FROM ubuntu:20.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    build-essential ca-certificates git libssl-dev zlib1g-dev && rm -rf /var/lib/apt/lists/*
# wrk2 vendors LuaJIT 2.0.3, whose low-address allocator fails under x86
# emulation on this Apple Silicon host. Pin LuaJIT 2.1 in GC64 mode instead;
# wrk2's old luaL_reg type name needs its luaL_Reg spelling.
RUN git clone https://github.com/giltene/wrk2.git /src/wrk2 && \
    cd /src/wrk2 && git checkout 44a94c17d8e6a0bac8559b53da76848e430cb7a7 && \
    rm -rf deps/luajit && \
    git clone https://github.com/LuaJIT/LuaJIT.git deps/luajit && \
    cd deps/luajit && git checkout c6ffc141a8762b41703f9287d63d93622a13dd8f && \
    cd ../.. && \
    sed -i 's/struct luaL_reg/luaL_Reg/g' src/script.c && \
    make -j2 && cp wrk /usr/local/bin/wrk2
ENTRYPOINT ["/usr/local/bin/wrk2"]
