# Docker network diagram

```mermaid
flowchart LR
  host["Host browser"] -->|"127.0.0.1:8000 by default"| dashboard["medguard"]
  subgraph management["Management bridge"]
    dashboard
  end
  subgraph boundary["Internal fixture bridge"]
    fixture["tamper-gateway:8090"]
  end
  subgraph healthcare["Internal healthcare bridge"]
    sender["telemetry-sender"]
    fhir["fhir-receiver:8001"]
    hl7["mllp-receiver:2575"]
    workers["Three monitor-simulator containers"]
    sender -->|"HTTP POST"| fhir
    sender -->|"TCP MLLP"| hl7
  end
  dashboard <-->|"Also attached to fixture bridge"| fixture
  sender <-->|"Also attached to fixture bridge"| fixture
```

Only `medguard` publishes a port, with an explicit loopback bind. The fixture service is reachable through the internal fixture bridge by the dashboard and sender. It has no direct attachment to the healthcare bridge, no raw receiver connection and no mounted application database. Docker bridge links use lab HTTP or MLLP/TCP. Receiver authenticity is derived from HMAC. SQLite file access is through a volume and does not create a database TCP endpoint.

- [Docker Compose networking](https://docs.docker.com/compose/how-tos/networking/)
