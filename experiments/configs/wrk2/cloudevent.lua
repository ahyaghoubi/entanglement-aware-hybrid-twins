-- wrk2 cross-check for the KTWIN Broker's structured CloudEvent HTTP path.
-- setup assigns a unique thread id; each request then gets a unique event id.
local next_thread_id = 0

function setup(thread)
  next_thread_id = next_thread_id + 1
  thread:set("thread_id", next_thread_id)
end

local counter = 0

function request()
  counter = counter + 1
  local event_id = string.format("wrk2-%d-%d-%d", os.time(), thread_id, counter)
  local timestamp = os.date("!%Y-%m-%dT%H:%M:%SZ")
  local body = string.format(
    '{"specversion":"1.0","id":"%s","type":"ktwin.real.ngsi-ld-city-parkingspot","source":"ngsi-ld-city-parkingspot-001","time":"%s","datacontenttype":"application/json","data":{"status":"free"}}',
    event_id, timestamp
  )
  return wrk.format("POST", "/", { ["Content-Type"] = "application/cloudevents+json" }, body)
end

function done(summary, latency, requests)
  print("WRK2_STATUS_ERRORS: " .. summary.errors.status)
  print("WRK2_SOCKET_ERRORS: " .. (summary.errors.connect + summary.errors.read +
        summary.errors.write + summary.errors.timeout))
end
