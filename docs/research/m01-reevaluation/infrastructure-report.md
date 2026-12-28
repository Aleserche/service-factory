# Infrastructure resource report — M01 re-evaluation

Prometheus window: `2026-12-28T18:42:00Z` → `2026-12-28T18:54:19Z` (step 15 s).

## Node metrics (factory-docker)

| Metric | Status | Min | Max | Avg | Peak at |
| --- | --- | ---: | ---: | ---: | --- |
| node_cpu_busy_pct | ok | 0.3556 | 39.32 | 8.109 | 2026-12-28T18:51:15Z |
| node_disk_io_util_pct | ok | 0.02 | 20.92 | 3.714 | 2026-12-28T18:51:30Z |
| node_disk_read_bytes_per_s | ok | 0 | 3.436e+05 | 5.748e+04 | 2026-12-28T18:42:45Z |
| node_disk_written_bytes_per_s | ok | 6.053e+04 | 1.645e+07 | 2.933e+06 | 2026-12-28T18:51:30Z |
| node_filesystem_used_pct | ok | 13.95 | 14.89 | 14.49 | 2026-12-28T18:51:15Z |
| node_load1 | ok | 0 | 1.42 | 0.3382 | 2026-12-28T18:51:15Z |
| node_mem_available_bytes | ok | 6.494e+09 | 7.566e+09 | 7.406e+09 | 2026-12-28T18:42:00Z |
| node_mem_used_pct | ok | 9.082 | 21.96 | 11 | 2026-12-28T18:51:15Z |
| node_network_receive_bytes_per_s | ok | 26.24 | 86.22 | 43.25 | 2026-12-28T18:42:00Z |
| node_network_transmit_bytes_per_s | ok | 460.2 | 2202 | 765.8 | 2026-12-28T18:42:00Z |
| node_oom_kills_5m | ok | 0 | 0 | 0 | 2026-12-28T18:42:00Z |

## Container metric attribution peaks

### container_cpu_cfs_throttled_seconds_per_s

Status: no_series

### container_cpu_cores

| Attribution | Containers | Peak value | Peak container |
| --- | ---: | ---: | --- |
| deepseek-v4.1-flash | 1 | 0.2059 | sf-resume-20261228T184403Z-pingpong-9ceec0 |
| hy4-flash | 2 | 0.2767 | sf-resume-20261228T184403Z-pingpong-60924b |
| monitoring | 2 | 0.01652 | docker-vm-cadvisor-1 |
| muse-ember-1.1 | 1 | 0.166 | sf-resume-20261228T184403Z-pingpong-210c82 |
| other-container | 1 | 0.03249 | affectionate_shockley |
| testcontainers-ryuk | 2 | 0.003378 | testcontainers-ryuk-9ddcb15c-7483-48c5-ab1c-cd7f20fc4abd |

### container_memory_working_set_bytes

| Attribution | Containers | Peak value | Peak container |
| --- | ---: | ---: | --- |
| deepseek-v4.1-flash | 4 | 3.01e+08 | sf-pingpong-0639419c33d6-kafka-1 |
| hy4-flash | 4 | 3.102e+08 | sf-pingpong-291547e1f477-kafka-1 |
| monitoring | 2 | 5.53e+07 | docker-vm-cadvisor-1 |
| muse-ember-1.1 | 3 | 3.087e+08 | sf-pingpong-421f52758ca7-kafka-1 |
| other-container | 3 | 4.958e+07 | affectionate_shockley |
| testcontainers-ryuk | 4 | 9.974e+06 | testcontainers-ryuk-e88a488c-2458-4aa8-bd47-01ffe93a45c4 |

### container_network_receive_bytes_per_s

| Attribution | Containers | Peak value | Peak container |
| --- | ---: | ---: | --- |
| deepseek-v4.1-flash | 1 | 6.279e+05 | sf-resume-20261228T184403Z-pingpong-9ceec0 |
| hy4-flash | 2 | 6.386e+05 | sf-resume-20261228T184403Z-pingpong-60924b |
| monitoring | 2 | 280 | docker-vm-cadvisor-1 |
| muse-ember-1.1 | 1 | 3.94e+05 | sf-resume-20261228T184403Z-pingpong-210c82 |
| other-container | 1 | 1.277e+06 | affectionate_shockley |
| testcontainers-ryuk | 2 | 56.33 | testcontainers-ryuk-9ddcb15c-7483-48c5-ab1c-cd7f20fc4abd |

### container_network_transmit_bytes_per_s

| Attribution | Containers | Peak value | Peak container |
| --- | ---: | ---: | --- |
| deepseek-v4.1-flash | 1 | 5.32e+04 | sf-resume-20261228T184403Z-pingpong-9ceec0 |
| hy4-flash | 2 | 5.319e+04 | sf-resume-20261228T184403Z-pingpong-60924b |
| monitoring | 2 | 3.866e+04 | docker-vm-cadvisor-1 |
| muse-ember-1.1 | 1 | 4.366e+04 | sf-resume-20261228T184403Z-pingpong-210c82 |
| other-container | 1 | 1.839e+04 | affectionate_shockley |
| testcontainers-ryuk | 2 | 11.8 | testcontainers-ryuk-9ddcb15c-7483-48c5-ab1c-cd7f20fc4abd |

### container_oom_events_total

Status: ok

## Gate execution overlap

{
  "gate_evidence_available": true,
  "gate_intervals_count": 30,
  "peak_concurrent_gate_operations": 3,
  "gate_overlap_seconds_ge2": 14.0,
  "fingerprint": "792da6a7d0db2fa0207037dc37d416905113004002774d3b545cd0b907d943cc"
}

## Interpretation

- Prometheus scrape interval: 15 s; targets `factory-vm-cadvisor`, `factory-vm-node` and `prometheus-pushgateway` were up before launch. No new high-cardinality labels were added and no shared home-lab infrastructure was modified.
- **Node CPU:** average busy 8.11%, peak 39.32% (`2026-12-28T18:51:15Z`), approximately 1.57 of 4 vCPUs; load1 peak 1.42. No sustained saturation.
- **Node memory:** average used 11.0%, peak 21.96% (approx. 1.69 GiB of 8 GiB); minimum available 6.49e9 bytes (~6.05 GiB); swap disabled.
- **Disk:** read peak 0.34 MB/s, write peak 16.45 MB/s, I/O-time peak 20.92%, filesystem used max 14.89%. Write bursts coincided with overlapping build/deploy work.
- **Network:** host interface peak rx 86.2 B/s and tx 2.20 KB/s (host filter excludes veth/docker/bridge); container-level peak rx 1.28 MB/s and tx 53.2 KB/s.
- **Containers:** per-run sum-of-peaks working set: DeepSeek 463.2 MiB, Hy4 551.1 MiB, Muse 480.4 MiB; other/testcontainers-ryuk 81.2 + 36.9 MiB. Sum of peaks is not a simultaneous total. Three random-named testcontainers containers could not be attributed to one run by labels; four Ryuk cleanup containers are listed separately. cAdvisor did not expose `container_cpu_cfs_throttled_seconds_total` (`no_series`), so CFS throttling could not be quantified.
- **OOM:** node OOM kills = 0; `container_oom_events_total` had 20 series with no nonzero increase.
- **Gate overlap:** 30 gate evidence intervals, 14.0 s with ≥2 concurrent gate operations, peak 3. No gate failed for resource contention. Without a controlled serial run, latency effects from contention cannot be isolated.
- **Provider throttling:** 0 rate-limit events and 0 provider request errors across 83 physical requests.
- **Conclusion:** no OOM, CPU/memory/disk saturation, or infrastructure-caused attempt failure was observed; no blocking resource contention occurred during this short series.
