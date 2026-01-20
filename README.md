# AWS RDS Disaster Recovery Testing Script

A comprehensive Python script for testing AWS RDS disaster recovery scenarios including Multi-AZ failover, snapshot restore, and Point-in-Time Recovery (PITR). This script automates DR testing workflows and provides detailed logging and validation.

## 🎯 Features

- **Multi-AZ Failover Testing**: Automatically triggers and validates RDS Multi-AZ failover operations
- **Snapshot Restore**: Restore RDS instances from manual or automated snapshots
- **Point-in-Time Recovery (PITR)**: Restore to specific timestamps with continuous recovery window support
- **Automated Snapshot Protection**: Automatically creates manual copies of automated snapshots before deletion
- **Comprehensive Logging**: Detailed logs with timestamps, summaries, and failure diagnostics
- **Safety Checks**: Pre-deletion verification, snapshot validation, and configuration warnings
- **Recovery Mode**: Resume failed restore operations using log file configuration
- **Flexible Configuration**: Support for restoring to same DB or creating new instances

## 📋 Prerequisites

### Dependencies

- **Python 3.6+**
- **boto3** (AWS SDK for Python)
- **AWS CLI** configured with appropriate credentials

### Required IAM Permissions

The script requires the following IAM permissions:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "rds:DescribeDBInstances",
        "rds:DescribeDBSnapshots",
        "rds:DescribeEvents",
        "rds:ModifyDBInstance",
        "rds:RebootDBInstance",
        "rds:DeleteDBInstance",
        "rds:CreateDBSnapshot",
        "rds:CopyDBSnapshot",
        "rds:RestoreDBInstanceFromDBSnapshot",
        "rds:RestoreDBInstanceToPointInTime",
        "rds:AddTagsToResource",
        "rds:ListTagsForResource",
        "sts:GetCallerIdentity"
      ],
      "Resource": "*"
    }
  ]
}
```

## 🚀 Installation

1. **Clone or download the script**:
   ```bash
   git clone <repository-url>
   cd AWS/DR
   ```

2. **Install dependencies**:
   ```bash
   pip install boto3
   ```

3. **Configure AWS credentials**:
   ```bash
   aws configure --profile your-profile-name
   ```

4. **Edit configuration** in `rds_dr_test.py`:
   - Set `AWS_PROFILE` and `AWS_REGION`
   - Configure `RDS_DB_INSTANCE_ID`
   - Enable desired test scenarios
   - Adjust timeouts and DB configuration as needed

## ⚙️ Configuration

### Basic Configuration

```python
# AWS Configuration
AWS_PROFILE = "your-aws-profile"
AWS_REGION = "us-west-2"

# RDS Configuration
RDS_DB_INSTANCE_ID = "your-db-instance-id"
RDS_CLUSTER_ID = ""  # Leave empty for single instance

# Test Scenarios
RDS_FAILOVER = True              # Test Multi-AZ failover
RDS_SNAPSHOT_RESTORE = False     # Test snapshot restore
RDS_PITR_RESTORE = False         # Test Point-in-Time Recovery
RDS_List_PITR_ONLY = False       # Only list PITR times (no operations)
```

### Restore Options

```python
# Restore to same DB (requires deletion) or create new DB
RESTORE_TO_SAME_DB = True   # True: Replace original | False: Create new with "-New" suffix

# Snapshot Configuration
SNAPSHOT_NAME = ""          # Leave empty to use latest automated snapshot
PITR_TIMESTAMP = "2026-01-05T21:44:30Z"  # ISO 8601 format
```

### Timeout Configuration

```python
FAILOVER_TIMEOUT = 400                    # Failover operation timeout (seconds)
RESTORE_TIMEOUT = 600                     # Restore operation timeout (seconds)
METADATA_UPDATE_TIMEOUT = 900            # Wait for AWS metadata updates (15 minutes)
RESTORE_MAX_WAIT_HOURS = 24              # Max wait for restore completion
DELETION_MAX_WAIT_HOURS = 2              # Max wait for deletion completion
```

### Database Configuration

The `DEFAULT_DB_CONFIG` dictionary contains default settings used when restoring instances. Customize these based on your requirements:

```python
DEFAULT_DB_CONFIG = {
    'DBInstanceClass': 'db.m5.large',
    'StorageType': 'gp3',
    'AllocatedStorage': 100,
    'Engine': 'postgres',
    'DBSubnetGroupName': 'your-subnet-group',
    'VpcSecurityGroupIds': ['sg-xxxxx'],
    'MultiAZ': True,
    # ... more settings
}
```

## 📖 Use Cases & Scenarios

### Scenario 1: Multi-AZ Failover Testing

**Use Case**: Validate that your RDS Multi-AZ setup can handle automatic failover during AZ outages.

**Configuration**:
```python
RDS_FAILOVER = True
RDS_SNAPSHOT_RESTORE = False
RDS_PITR_RESTORE = False
```

**What It Does**:
1. Verifies Multi-AZ is enabled
2. Captures initial AZ and endpoint information
3. Triggers forced failover using `RebootDBInstance` with `ForceFailover=True`
4. Monitors AZ change in real-time
5. Validates endpoint remains stable
6. Checks AWS event logs to confirm failover (not in-place reboot)
7. Generates detailed summary with timing and AZ information

**Expected Result**: Database successfully fails over to secondary AZ, endpoint remains unchanged, all connections continue working.

---

### Scenario 2: Snapshot Restore to Same DB

**Use Case**: Test restoring a database from a snapshot, replacing the existing instance.

**Configuration**:
```python
RDS_SNAPSHOT_RESTORE = True
RESTORE_TO_SAME_DB = True
SNAPSHOT_NAME = "rds:your-db-2026-01-20-22-28"  # or leave empty for latest
```

**What It Does**:
1. Validates snapshot exists and is available
2. If using automated snapshot: Creates manual copy (automated snapshots are deleted with DB)
3. Prompts for optional final snapshot before deletion
4. Deletes existing DB instance (if exists)
5. Waits for deletion to complete
6. Restores from snapshot with original configuration
7. Applies tags and settings
8. Verifies restore completion and endpoint

**Expected Result**: Database is restored from snapshot, endpoint remains the same, all data from snapshot time is available.

**⚠️ Important**: This scenario **deletes** the existing database. Ensure you have backups!

---

### Scenario 3: Snapshot Restore to New DB

**Use Case**: Test restore without affecting the original database (safe testing).

**Configuration**:
```python
RDS_SNAPSHOT_RESTORE = True
RESTORE_TO_SAME_DB = False  # Creates new DB with "-New" suffix
SNAPSHOT_NAME = ""  # Uses latest automated snapshot
```

**What It Does**:
1. Creates new DB instance with `-New` suffix (e.g., `your-db-New`)
2. Restores from snapshot to new instance
3. Original database remains untouched
4. Both databases exist simultaneously

**Expected Result**: New database created with restored data, original database unchanged.

---

### Scenario 4: Point-in-Time Recovery (PITR)

**Use Case**: Restore database to a specific point in time (e.g., before accidental data deletion).

**Configuration**:
```python
RDS_PITR_RESTORE = True
PITR_TIMESTAMP = "2026-01-05T21:44:30Z"  # ISO 8601 format
RESTORE_TO_SAME_DB = True  # or False for new DB
```

**What It Does**:
1. Validates PITR is available (automated backups enabled)
2. Verifies restore timestamp is within recovery window
3. Restores to specified timestamp
4. Applies configuration and tags
5. Validates restore completion

**Expected Result**: Database restored to exact point in time specified.

---

### Scenario 5: List PITR Restore Times

**Use Case**: Discover available restore windows and automated snapshot reference points.

**Configuration**:
```python
RDS_List_PITR_ONLY = True  # Only lists times, no operations
```

**What It Does**:
1. Determines PITR recovery window (earliest snapshot to LatestRestorableTime)
2. Lists all automated snapshots as reference points
3. Explains continuous nature of PITR
4. Provides usage instructions

**Expected Result**: Detailed list of available restore times and window information.

---

### Scenario 6: Recovery Mode

**Use Case**: Resume a failed restore operation after DB was deleted but restore failed.

**Configuration**:
```python
RECOVERY_MODE = True
RECOVERY_LOG_FILE = "logs/rds_dr_test_20260120_155547.log"
```

**What It Does**:
1. Reads original configuration from log file
2. Skips DB existence checks (assumes already deleted)
3. Attempts restore using saved configuration
4. Applies original settings and tags

**Expected Result**: Successfully completes restore that previously failed.

---

## 🔧 How It Works

### Multi-AZ Failover Logic

1. **Pre-Failover Validation**:
   - Checks DB status is `available`
   - Verifies no pending modifications
   - Confirms Multi-AZ is enabled

2. **Failover Initiation**:
   - Uses `RebootDBInstance` with `ForceFailover=True`
   - Captures failover start time for event filtering

3. **Real-Time Monitoring**:
   - Polls DB status every 10 seconds
   - Monitors `AvailabilityZone` field for changes
   - Tracks endpoint stability

4. **Event-Based Verification**:
   - Queries AWS event logs for failover confirmation
   - Distinguishes between actual failover and in-place reboot
   - Validates failover completion events

5. **Post-Failover Validation**:
   - Waits for metadata updates (up to 15 minutes)
   - Verifies AZ change occurred
   - Confirms endpoint unchanged
   - Generates detailed summary

### Snapshot Restore Logic

1. **Snapshot Validation**:
   - Verifies snapshot exists and is `available`
   - Checks snapshot type (automated vs manual)
   - If automated + restoring to same DB: Creates manual copy

2. **Pre-Deletion Safety**:
   - **CRITICAL**: Validates snapshot is available before any deletion
   - Shows pre-deletion verification summary
   - Stops if snapshot is missing or unavailable

3. **Automated Snapshot Protection**:
   - Detects automated snapshots (by type or "rds:" prefix)
   - Creates manual copy with valid identifier format
   - Waits for copy completion (up to 30 minutes)
   - Uses manual copy for restore

4. **Deletion Process** (if `RESTORE_TO_SAME_DB = True`):
   - Prompts for optional final snapshot
   - Deletes existing DB instance
   - Waits indefinitely for deletion completion
   - Validates deletion before proceeding

5. **Restore Process**:
   - Restores from snapshot with original configuration
   - Applies tags and settings
   - Waits for restore completion
   - Verifies endpoint and status

### PITR Logic

1. **Recovery Window Detection**:
   - Finds earliest automated snapshot
   - Gets `LatestRestorableTime` from DB instance
   - Calculates `EarliestRestorableTime` if needed

2. **Timestamp Validation**:
   - Verifies timestamp is within recovery window
   - Validates ISO 8601 format

3. **Restore Process**:
   - Uses `RestoreDBInstanceToPointInTime`
   - Applies configuration and tags
   - Monitors restore progress

### Safety Features

- **Snapshot Validation**: Always verifies snapshot exists before deletion
- **Pre-Deletion Verification**: Shows confirmation summary before any destructive operations
- **Automated Snapshot Protection**: Automatically creates manual copies to prevent data loss
- **Configuration Warnings**: Alerts when conflicting options are enabled
- **Recovery Mode**: Resume failed operations without losing configuration
- **Comprehensive Logging**: All operations logged with timestamps for audit trail

## 📊 Output & Logging

### Console Output

The script provides real-time console output with:
- ✓ Success indicators
- ✗ Failure indicators
- ⚠ Warning messages
- Progress updates with timestamps

### Log Files

All operations are logged to timestamped files in the `logs/` directory:
```
logs/rds_dr_test_YYYYMMDD_HHMMSS.log
```

### Log Contents

Each log file includes:
- Configuration used
- Step-by-step operation details
- Timing information
- Error messages and diagnostics
- **Summary Section** (on completion):
  - Start time
  - Primary region/AZ before and after failover
  - Time taken
  - Endpoint information
  - DB configuration
  - Failover process details
  - Failure reasons (if any)

### Example Summary

```
======================================================================
FAILOVER TEST SUMMARY
======================================================================
Start Time: 2026-01-20 15:16:25 UTC
End Time: 2026-01-20 15:18:45 UTC
Duration: 0:02:20

Primary Region: us-west-2
Primary AZ Before: us-west-2d
Primary AZ After: us-west-2b
Secondary AZ: us-west-2a

Endpoint: test-db.xxxxx.us-west-2.rds.amazonaws.com
Port: 5432
Status: available

Result: PASSED
======================================================================
```

## 🛡️ Safety Considerations

### Before Running

1. **Backup Verification**: Ensure you have valid snapshots or automated backups enabled
2. **Test Environment**: Consider testing in non-production first
3. **Snapshot Validation**: Script validates snapshots, but double-check manually
4. **Configuration Review**: Review all configuration settings before execution

### When `RESTORE_TO_SAME_DB = True`

⚠️ **WARNING**: This will **DELETE** the existing database!

- Script validates snapshot exists before deletion
- Prompts for optional final snapshot
- Shows pre-deletion verification summary
- Cannot proceed without valid snapshot

### Automated Snapshot Handling

- Automated snapshots are **automatically deleted** when DB instance is deleted
- Script automatically creates manual copy if needed
- Manual copies persist after DB deletion
- No data loss when using automated snapshots

## 🔍 Troubleshooting

### Failover Not Detected

**Issue**: Script reports failover but AZ doesn't change.

**Solution**: 
- AWS metadata updates can take 5-15 minutes
- Script waits up to 15 minutes for metadata updates
- Check AWS console and event logs manually
- Review log file for detailed diagnostics

### Snapshot Not Found

**Issue**: `DBSnapshotNotFoundFault` error.

**Solutions**:
- Verify snapshot name is correct
- Check snapshot exists in same region
- Ensure snapshot is `available` (not `creating` or `deleted`)
- For automated snapshots, check backup retention period

### Restore Timeout

**Issue**: Restore takes longer than expected.

**Solutions**:
- Increase `RESTORE_MAX_WAIT_HOURS` (default: 24 hours)
- Set to `None` for unlimited wait time
- Check DB size and storage type
- Monitor AWS console for progress

### Invalid Snapshot Identifier

**Issue**: `InvalidParameterValue` when copying automated snapshot.

**Solution**: 
- Script automatically handles this by cleaning identifiers
- Removes "rds:" prefix
- Ensures valid AWS naming format
- If issue persists, check snapshot name format

### DB Instance Already Exists

**Issue**: `DBInstanceAlreadyExists` error.

**Solutions**:
- Set `RESTORE_TO_SAME_DB = False` to create new DB
- Or delete existing instance first
- Script will prompt to delete if `RESTORE_TO_SAME_DB = True`

## 📝 Examples

### Example 1: Test Failover Only

```python
RDS_FAILOVER = True
RDS_SNAPSHOT_RESTORE = False
RDS_PITR_RESTORE = False
```

### Example 2: Restore from Latest Snapshot to New DB

```python
RDS_SNAPSHOT_RESTORE = True
RESTORE_TO_SAME_DB = False
SNAPSHOT_NAME = ""  # Uses latest automated snapshot
```

### Example 3: Restore to Specific Point in Time

```python
RDS_PITR_RESTORE = True
PITR_TIMESTAMP = "2026-01-20T15:30:00Z"
RESTORE_TO_SAME_DB = False  # Safe: creates new DB
```

### Example 4: List Available PITR Times

```python
RDS_List_PITR_ONLY = True
# All other test flags are ignored
```

## 🤝 Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

## 📄 License

This script is provided as-is for disaster recovery testing purposes. Use at your own risk.

## ⚠️ Disclaimer

**This script performs destructive operations** (database deletion, failover, restore). Always:
- Test in non-production environments first
- Verify backups before running
- Review configuration carefully
- Monitor operations closely
- Have a rollback plan

The authors are not responsible for any data loss or service disruption resulting from the use of this script.

## 📞 Support

For issues, questions, or contributions, please open an issue on GitHub.

---

**Last Updated**: January 2026
**Version**: 1.0
**Python**: 3.6+
**AWS SDK**: boto3
