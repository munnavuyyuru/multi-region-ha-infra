## Disaster Recovery Failover Drill — Results

**Date:** December 3, 2026
**Primary region:** Mumbai (`ap-south-1`)
**Disaster recovery region:** Singapore (`ap-southeast-1`)

### Database promotion

The Singapore PostgreSQL read replica was promoted to a standalone database instance using the Amazon RDS `PromoteReadReplica` operation.

- Promotion request: 13:24:27 UTC
- RDS promotion-completed event: 13:25:35.554 UTC
- Measured promotion duration: 68.554 seconds

### Application recovery

During the drill, the first failed write was observed at 13:18:34 UTC. The first successful write against the Singapore application was observed at 13:27:29 UTC.

- Observed failed-write interval: 8 minutes 55 seconds
- Time from database promotion completion to first successful write: 1 minute 53.446 seconds

### Recovery metrics and limitations

- Final RTO was not established because the exact outage-injection timestamp was not recorded.
- RPO was not measured because replica-lag data at the time of promotion was unavailable.
- The observed failed-write interval is reported separately from final RTO.
- Database promotion and application recovery were demonstrated through a controlled manual failover exercise.

### Outcome

The exercise demonstrated cross-region PostgreSQL read-replica promotion, application write-enable configuration, and successful write recovery in the Singapore region.
