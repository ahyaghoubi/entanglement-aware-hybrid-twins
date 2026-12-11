"""The functional delivery gate must cover the broker's MQTT ingress hop."""

from rehearsal import service_delivery


def test_queues_drained_requires_mqtt_ingress_consumer() -> None:
    rows = {
        service_delivery.MQTT_INGRESS_QUEUE: {
            "ready": 0, "unacknowledged": 0, "consumers": 1,
        },
        **{
            prefix + "test": {"ready": 0, "unacknowledged": 0, "consumers": 1}
            for prefix in service_delivery.SERVICE_QUEUE_PREFIXES
        },
    }
    assert service_delivery.queues_drained(rows)
    assert not service_delivery.queues_drained({
        **rows, service_delivery.MQTT_INGRESS_QUEUE: {
            "ready": 8700, "unacknowledged": 0, "consumers": 0,
        },
    })
    without_ingress = dict(rows)
    del without_ingress[service_delivery.MQTT_INGRESS_QUEUE]
    assert not service_delivery.queues_drained(without_ingress)
