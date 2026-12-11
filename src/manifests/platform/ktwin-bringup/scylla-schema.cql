-- KTWIN event-store schema from Open-Digital-Twin/ktwin-event-store
-- digitaltwin/alphaAPI at 7e6929b058c416a6174e200e133a3cdd45a73843.
-- The current Scylla release requires NetworkTopologyStrategy; the upstream
-- SimpleStrategy keyspace definition cannot be used with default tablets.
CREATE KEYSPACE IF NOT EXISTS ktwin WITH replication =
  {'class': 'NetworkTopologyStrategy', 'us-east-1': 1}
  AND tablets = {'enabled': false};

USE ktwin;

CREATE TABLE IF NOT EXISTS twin_interface (
  id text,
  name text,
  active boolean,
  parent text,
  data_definition text,
  created_at timestamp,
  PRIMARY KEY ((id))
);

CREATE TABLE IF NOT EXISTS twin_instance (
  id text,
  name text,
  interface_id text,
  active boolean,
  parent text,
  last_event_data text,
  created_at timestamp,
  PRIMARY KEY ((interface_id, id))
);

CREATE TABLE IF NOT EXISTS twin_event (
  id text,
  time timestamp,
  type text,
  source text,
  instance_id text,
  interface_id text,
  event_data text,
  created_at timestamp,
  PRIMARY KEY ((interface_id, instance_id), created_at)
) WITH CLUSTERING ORDER BY (created_at DESC);
