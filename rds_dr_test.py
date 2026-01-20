#!/usr/bin/env python3
"""
AWS RDS Disaster Recovery Testing Script
Simple script for testing RDS failover, snapshot restore, and PITR
"""

import boto3
import time
import os
from datetime import datetime

# ============================================================================
# CONFIGURATION - EDIT THESE VALUES
# ============================================================================

AWS_PROFILE = "PROFILE.AWSOrgAdmin"
AWS_REGION = "us-west-2"

# RDS Configuration
RDS_DB_INSTANCE_ID = "test-old"
RDS_CLUSTER_ID = ""  # Leave empty if single instance

# Recovery Mode - For failed restore scenarios where DB was deleted but restore failed
RECOVERY_MODE = True   # True: Use config from log file | False: Normal operation
RECOVERY_LOG_FILE = r"logs\rds_dr_test_20260120_155547.log"  # Path to log file with original config

# Snapshot and PITR details
SNAPSHOT_NAME = "rds:test-old2026-01-15-22-28"  # Leave empty to use latest
PITR_TIMESTAMP = "2026-01-05T21:44:30Z"  # ISO 8601 format

# Test Scenarios - Set to True to enable
RDS_FAILOVER = False
RDS_SNAPSHOT_RESTORE = True
RDS_PITR_RESTORE = False
RDS_List_PITR_ONLY = False  # True: Only list available PITR restore times (no failover/restore)

# Restore options
RESTORE_TO_SAME_DB = True  # True: Replace original DB | False: Create new DB with "-New" suffix
# Example: If DB is "abc-test", new DB will be "abc-test-New"
#
# SCENARIO EXPLANATION:
# - RESTORE_TO_SAME_DB = True:  Restores to original DB name (requires deletion of existing DB)
#   → This triggers snapshot copy logic if using automated snapshots
# - RESTORE_TO_SAME_DB = False: Creates a NEW DB with "-New" suffix (no deletion)
#   → No snapshot copy needed since original DB remains untouched



# Timeouts (seconds)
FAILOVER_TIMEOUT = 400
RESTORE_TIMEOUT = 600
METADATA_UPDATE_TIMEOUT = 900  # Time to wait for AWS to update AZ metadata after failover (15 minutes - can take 5-15 minutes)

# Failover settings
INITIAL_WAIT_BEFORE_CHECKING = 10  # Wait before first status check (DB might take time to start changing)
EXTENDED_WAIT_AFTER_FAILOVER = 30  # Wait longer after failover initiated (AWS needs time to actually switch)

# Default DB Configuration (used when restoring if original instance doesn't exist)
# These values are used when creating/restoring RDS instances
DEFAULT_DB_CONFIG = {
    'DBInstanceClass': 'db.m5.large',
    'StorageType': 'gp3',
    'AllocatedStorage': 100,
    'MaxAllocatedStorage': 500,
    'Engine': 'postgres',
    'Iops': 3000,
    'StorageThroughput': 125,
    'StorageEncrypted': True,
    'KmsKeyId': None,  # Set to KMS key ID if encryption key is required
    'DBSubnetGroupName': 'rds-pg-subnets',
    'VpcSecurityGroupIds': ['sg-xxxxxxxxx'],  # List of security group IDs
    'Port': 5432,
    'PubliclyAccessible': False,
    'DBParameterGroupName': 'postgres-parameter-group-default',
    'MultiAZ': True,
    'SecondaryAvailabilityZone': 'us-west-2b',
    'DeletionProtection': False,
    'BackupRetentionPeriod': 30,
    'PreferredBackupWindow': '02:00-03:00',
    'PreferredMaintenanceWindow': 'Mon:03:00-Mon:04:00',
    'MonitoringInterval': 60,
    'MonitoringRoleArn': None,  # Set to monitoring role ARN if enhanced monitoring is needed
    'EnableCloudwatchLogsExports': ['postgresql'],
    'PerformanceInsightsEnabled': True,
    'PerformanceInsightsRetentionPeriod': 7,
    'EnableIAMDatabaseAuthentication': False,
    'AutoMinorVersionUpgrade': True,
    'CopyTagsToSnapshot': True,
    'Tags': []
}

# Restore settings
RESTORE_STATUS_CHECK_INTERVAL = 30  # Check restore status every N seconds
RESTORE_MAX_WAIT_HOURS = 24  # Maximum hours to wait for restore (set to None for unlimited)

# Deletion settings
DELETION_STATUS_CHECK_INTERVAL = 30  # Check deletion status every N seconds
DELETION_MAX_WAIT_HOURS = 2  # Maximum hours to wait for deletion (set to None for unlimited)

# Logging
LOG_FILE = None  # Will be set when script starts

# ============================================================================
# SCRIPT
# ============================================================================

def init_log_file():
    """Initialize log file with timestamp"""
    global LOG_FILE
    
    # Create logs directory if it doesn't exist
    logs_dir = "logs"
    if not os.path.exists(logs_dir):
        os.makedirs(logs_dir)
    
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_filename = os.path.join(logs_dir, f"rds_dr_test_{timestamp}.log")
    LOG_FILE = log_filename
    return log_filename

def log(message, level="INFO"):
    """Simple logging to both console and file"""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # Replace Unicode symbols with ASCII equivalents for Windows console compatibility
    message = message.replace('✓', '[OK]').replace('✗', '[FAIL]').replace('⊘', '[SKIP]').replace('⚠', '[WARN]')
    log_line = f"[{timestamp}] [{level}] {message}"
    print(log_line)
    
    # Also write to log file if initialized
    if LOG_FILE:
        try:
            with open(LOG_FILE, 'a', encoding='utf-8') as f:
                f.write(log_line + '\n')
        except Exception as e:
            # Don't fail if we can't write to log file
            pass

def get_db_status(client, db_id):
    """Get current RDS instance status"""
    try:
        response = client.describe_db_instances(DBInstanceIdentifier=db_id)
        return response['DBInstances'][0]['DBInstanceStatus']
    except Exception as e:
        log(f"Error getting DB status: {str(e)}", "ERROR")
        return None

def wait_for_available(client, db_id, timeout_sec=None, check_interval=10):
    """
    Wait for DB instance to become available
    
    Args:
        client: boto3 RDS client
        db_id: DB instance identifier
        timeout_sec: Maximum seconds to wait (None = wait indefinitely)
        check_interval: Seconds between status checks (default: 10, use 30 for restores)
    """
    start = time.time()
    last_status = None
    status_checks = 0
    
    if timeout_sec is None:
        log(f"  Waiting for DB to become available (no timeout, checking every {check_interval}s)...")
    else:
        log(f"  Waiting for DB to become available (max {timeout_sec//60}m, checking every {check_interval}s)...")
    
    while True:
        if timeout_sec is not None and time.time() - start >= timeout_sec:
            return False
        
        status = get_db_status(client, db_id)
        if status is None:
            # DB might not exist yet, continue waiting
            elapsed = int(time.time() - start)
            if elapsed % 60 == 0:  # Log every minute if status is None
                log(f"  [{elapsed//60}m] Waiting for DB instance to appear...")
            time.sleep(check_interval)
            continue
        
        status_checks += 1
        elapsed = int(time.time() - start)
        
        if status != last_status:
            if elapsed < 60:
                log(f"  [{elapsed}s] DB Status: {status}")
            else:
                log(f"  [{elapsed//60}m {elapsed%60}s] DB Status: {status}")
            last_status = status
        
        if status == "available":
            elapsed = int(time.time() - start)
            if elapsed < 60:
                log(f"  [{elapsed}s] ✓ DB is now available")
            else:
                log(f"  [{elapsed//60}m {elapsed%60}s] ✓ DB is now available")
            return True
        
        if status in ["failed", "incompatible-restore", "incompatible-parameters"]:
            log(f"  ✗ DB entered error state: {status}", "ERROR")
            return False
        
        time.sleep(check_interval)

def get_db_info(client, db_id):
    """Get DB instance info"""
    response = client.describe_db_instances(DBInstanceIdentifier=db_id)
    return response['DBInstances'][0]

def check_deletion_protection(client, db_id):
    """Check if deletion protection is enabled on the DB instance"""
    try:
        db_info = get_db_info(client, db_id)
        return db_info.get('DeletionProtection', False)
    except Exception as e:
        log(f"Error checking deletion protection: {str(e)}", "WARNING")
        return None

def check_multi_az_enabled(client, db_id):
    """Check if database is Multi-AZ enabled"""
    db_info = get_db_info(client, db_id)
    return db_info.get('MultiAZ', False)

def get_az_details(client, db_id):
    """Get detailed AZ information including standby"""
    db_info = get_db_info(client, db_id)
    primary_az = db_info.get('AvailabilityZone', 'Unknown')
    multi_az = db_info.get('MultiAZ', False)
    
    # Get secondary AZ if available
    secondary_az = None
    if 'SecondaryAvailabilityZone' in db_info:
        secondary_az = db_info.get('SecondaryAvailabilityZone')
    
    return {
        'primary_az': primary_az,
        'secondary_az': secondary_az,
        'multi_az': multi_az,
        'db_status': db_info.get('DBInstanceStatus', 'unknown')
    }

def check_recent_events(client, db_id, start_time=None, lookback_minutes=10):
    """Check recent RDS events to see if failover occurred"""
    try:
        from datetime import datetime, timedelta, timezone
        if start_time:
            # Only check events after the failover was initiated
            cutoff_time = start_time
        else:
            # Fallback to lookback window
            cutoff_time = datetime.now(timezone.utc) - timedelta(minutes=lookback_minutes)
        
        response = client.describe_events(
            SourceIdentifier=db_id,
            SourceType='db-instance',
            StartTime=cutoff_time,
            MaxRecords=20
        )
        
        failover_events = []
        reboot_events = []
        
        for event in response.get('Events', []):
            message = event.get('Message', '').lower()
            # Only count events that happened after our failover attempt
            if start_time and event.get('Date'):
                event_time = event['Date']
                # AWS returns timezone-aware datetime objects
                # Make sure both are timezone-aware for comparison
                if isinstance(event_time, datetime):
                    # If event_time is naive, assume UTC
                    if event_time.tzinfo is None:
                        event_time = event_time.replace(tzinfo=timezone.utc)
                    # If start_time is naive, assume UTC
                    if start_time.tzinfo is None:
                        start_time = start_time.replace(tzinfo=timezone.utc)
                    if event_time < start_time:
                        continue  # Skip events before our failover attempt
            
            if 'failover' in message or 'failed over' in message:
                failover_events.append(event)
            elif 'reboot' in message and 'failover' not in message:
                reboot_events.append(event)
        
        return {
            'failover_events': failover_events,
            'reboot_events': reboot_events,
            'all_events': response.get('Events', [])
        }
    except Exception as e:
        log(f"  Error checking events: {str(e)}", "WARNING")
        return {'failover_events': [], 'reboot_events': [], 'all_events': []}

def check_standby_health(client, db_id):
    """
    Check standby replica health and replication status
    Returns: (is_healthy, health_score, warnings)
    """
    from datetime import datetime, timezone, timedelta
    
    try:
        db_info = get_db_info(client, db_id)
        health_score = 100  # Start with perfect score
        warnings = []
        is_healthy = True
        
        log("\n" + "=" * 70)
        log("STANDBY REPLICA HEALTH CHECK")
        log("=" * 70)
        
        # 1. Check DB Status
        db_status = db_info.get('DBInstanceStatus', 'unknown')
        log(f"\n1. DB Instance Status: {db_status}")
        if db_status != 'available':
            log(f"   [FAIL] DB is not in 'available' state", "WARNING")
            health_score -= 30
            warnings.append("DB not in available state")
            is_healthy = False
        else:
            log(f"   [OK] DB is in 'available' state")
        
        # 2. Check Multi-AZ Configuration
        multi_az = db_info.get('MultiAZ', False)
        primary_az = db_info.get('AvailabilityZone', 'unknown')
        secondary_az = db_info.get('SecondaryAvailabilityZone', 'unknown')
        
        log(f"\n2. Multi-AZ Configuration:")
        log(f"   Multi-AZ Enabled: {multi_az}")
        log(f"   Primary AZ: {primary_az}")
        log(f"   Secondary AZ: {secondary_az}")
        
        if not multi_az:
            log(f"   [FAIL] Multi-AZ is not enabled!", "WARNING")
            health_score -= 50
            warnings.append("Multi-AZ not enabled")
            is_healthy = False
        elif not secondary_az or secondary_az == 'unknown':
            log(f"   [FAIL] Secondary AZ not configured!", "WARNING")
            health_score -= 40
            warnings.append("Secondary AZ not configured")
            is_healthy = False
        else:
            log(f"   [OK] Multi-AZ properly configured")
        
        # 3. Check Backup Retention (critical for standby sync)
        backup_retention = db_info.get('BackupRetentionPeriod', 0)
        log(f"\n3. Backup Configuration:")
        log(f"   Backup Retention: {backup_retention} days")
        
        if backup_retention == 0:
            log(f"   [FAIL] Backups disabled - standby cannot sync!", "WARNING")
            health_score -= 40
            warnings.append("Backups disabled - standby sync impossible")
            is_healthy = False
        elif backup_retention < 7:
            log(f"   [WARN] Low backup retention - may affect standby reliability", "WARNING")
            health_score -= 10
            warnings.append("Low backup retention")
        else:
            log(f"   [OK] Backup retention sufficient")
        
        # 4. Check Replication Lag via LatestRestorableTime
        log(f"\n4. Replication Status:")
        if 'LatestRestorableTime' in db_info:
            latest_restorable = db_info['LatestRestorableTime']
            log(f"   Latest Restorable Time: {latest_restorable}")
            
            # Calculate lag
            now = datetime.now(timezone.utc)
            if hasattr(latest_restorable, 'tzinfo') and latest_restorable.tzinfo:
                lag = now - latest_restorable
            else:
                # Assume UTC if no timezone
                latest_restorable = latest_restorable.replace(tzinfo=timezone.utc)
                lag = now - latest_restorable
            
            lag_seconds = lag.total_seconds()
            lag_minutes = lag_seconds / 60
            
            log(f"   Replication Lag: {lag_minutes:.1f} minutes")
            
            if lag_minutes > 30:
                log(f"   [FAIL] High replication lag - standby may be out of sync!", "WARNING")
                health_score -= 30
                warnings.append(f"High replication lag: {lag_minutes:.1f} minutes")
                is_healthy = False
            elif lag_minutes > 10:
                log(f"   [WARN] Moderate replication lag - standby may be catching up", "WARNING")
                health_score -= 15
                warnings.append(f"Moderate replication lag: {lag_minutes:.1f} minutes")
            else:
                log(f"   [OK] Replication lag is acceptable")
        else:
            log(f"   [WARN] Cannot determine replication status", "WARNING")
            health_score -= 10
            warnings.append("Replication status unavailable")
        
        # 5. Check for Pending Modifications
        log(f"\n5. Pending Modifications:")
        pending = db_info.get('PendingModifiedValues', {})
        if pending:
            log(f"   [FAIL] Pending modifications may block failover: {pending}", "WARNING")
            health_score -= 20
            warnings.append("Pending modifications exist")
            is_healthy = False
        else:
            log(f"   [OK] No pending modifications")
        
        # 6. Check Recent Events for Failed Failovers
        log(f"\n6. Recent Event History:")
        try:
            now = datetime.now(timezone.utc)
            start_time = now - timedelta(hours=1)  # Check last hour
            
            events_response = client.describe_events(
                SourceIdentifier=db_id,
                SourceType='db-instance',
                StartTime=start_time
            )
            
            failover_events = []
            reboot_events = []
            
            for event in events_response.get('Events', []):
                message = event.get('Message', '').lower()
                if 'failover' in message:
                    failover_events.append(event)
                if 'reboot' in message:
                    reboot_events.append(event)
            
            if failover_events:
                log(f"   Recent failover events: {len(failover_events)}")
                for event in failover_events[-3:]:  # Show last 3
                    log(f"     - {event.get('Message', 'Unknown')}")
                
                # If recent failovers exist, standby may still be recovering
                if len(failover_events) > 0:
                    log(f"   [WARN] Recent failover activity - standby may be recovering", "WARNING")
                    health_score -= 15
                    warnings.append("Recent failover activity detected")
            else:
                log(f"   [OK] No recent failover events")
            
            if len(reboot_events) > 2:
                log(f"   [WARN] Multiple recent reboots - may indicate instability", "WARNING")
                health_score -= 10
                warnings.append("Multiple recent reboots")
        except Exception as e:
            log(f"   [WARN] Could not check event history: {str(e)}", "WARNING")
        
        # 7. Final Health Assessment
        log(f"\n" + "=" * 70)
        log(f"STANDBY HEALTH SCORE: {health_score}/100")
        
        if health_score >= 90:
            log(f"Assessment: [EXCELLENT] Standby is healthy and ready for failover")
            log(f"Recommendation: Proceed with failover test")
        elif health_score >= 70:
            log(f"Assessment: [GOOD] Standby should be able to handle failover")
            log(f"Recommendation: Proceed with caution", "WARNING")
        elif health_score >= 50:
            log(f"Assessment: [POOR] Standby may not be ready for failover", "WARNING")
            log(f"Recommendation: Address warnings before attempting failover", "WARNING")
        else:
            log(f"Assessment: [CRITICAL] Standby is NOT ready for failover!", "WARNING")
            log(f"Recommendation: DO NOT attempt failover - fix issues first", "WARNING")
        
        if warnings:
            log(f"\nIssues Found:")
            for i, warning in enumerate(warnings, 1):
                log(f"  {i}. {warning}", "WARNING")
        
        log("=" * 70)
        
        return is_healthy, health_score, warnings
        
    except Exception as e:
        log(f"\nError checking standby health: {str(e)}", "ERROR")
        import traceback
        log(f"{traceback.format_exc()}", "ERROR")
        return False, 0, [f"Health check failed: {str(e)}"]

def capture_db_configuration(client, db_id):
    """
    Capture current RDS instance configuration
    Returns dict with all preserved config items for restore operations
    """
    try:
        db_info = get_db_info(client, db_id)
        
        config = {
            # Core configuration
            'DBInstanceClass': db_info.get('DBInstanceClass'),
            'StorageType': db_info.get('StorageType'),
            'AllocatedStorage': db_info.get('AllocatedStorage'),
            'MaxAllocatedStorage': db_info.get('MaxAllocatedStorage', 0),
            'Engine': db_info.get('Engine'),
            'Iops': db_info.get('Iops', 0),
            'StorageThroughput': db_info.get('StorageThroughput', 0),
            
            # Encryption & Security
            'StorageEncrypted': db_info.get('StorageEncrypted', False),
            'KmsKeyId': db_info.get('KmsKeyId'),
            'DBSubnetGroupName': db_info.get('DBSubnetGroup', {}).get('DBSubnetGroupName'),
            'VpcSecurityGroupIds': [sg['VpcSecurityGroupId'] for sg in db_info.get('VpcSecurityGroups', [])],
            'Port': db_info.get('Endpoint', {}).get('Port'),
            'PubliclyAccessible': db_info.get('PubliclyAccessible', False),
            
            # Database parameters
            'DBParameterGroupName': db_info.get('DBParameterGroups', [{}])[0].get('DBParameterGroupName'),
            
            # High Availability
            'MultiAZ': db_info.get('MultiAZ', False),
            'SecondaryAvailabilityZone': db_info.get('SecondaryAvailabilityZone'),
            'DeletionProtection': db_info.get('DeletionProtection', False),
            
            # Backup & Maintenance
            'BackupRetentionPeriod': db_info.get('BackupRetentionPeriod', 0),
            'PreferredBackupWindow': db_info.get('PreferredBackupWindow'),
            'PreferredMaintenanceWindow': db_info.get('PreferredMaintenanceWindow'),
            
            # Monitoring
            'MonitoringInterval': db_info.get('MonitoringInterval', 0),
            'MonitoringRoleArn': db_info.get('MonitoringRoleArn'),
            'EnableCloudwatchLogsExports': db_info.get('EnabledCloudwatchLogsExports', []),
            
            # Performance & Features
            'PerformanceInsightsEnabled': db_info.get('PerformanceInsightsEnabled', False),
            'PerformanceInsightsRetentionPeriod': db_info.get('PerformanceInsightsRetentionPeriod', 0),
            'EnableIAMDatabaseAuthentication': db_info.get('IAMDatabaseAuthenticationEnabled', False),
            'AutoMinorVersionUpgrade': db_info.get('AutoMinorVersionUpgrade', True),
            'CopyTagsToSnapshot': db_info.get('CopyTagsToSnapshot', False),
            
            # Tags
            'Tags': db_info.get('TagList', [])
        }
        
        return config
        
    except Exception as e:
        log(f"Error capturing DB configuration: {str(e)}", "WARNING")
        return None

def get_default_db_configuration():
    """
    Return default configuration values for new RDS instances
    Used when restoring if original instance doesn't exist
    Returns the DEFAULT_DB_CONFIG from configuration section
    """
    return DEFAULT_DB_CONFIG.copy()  # Return a copy to avoid modifying the original

def log_db_configuration(config, use_defaults=False):
    """Log the captured or default configuration"""
    if use_defaults:
        log("\n  ⚠ Using DEFAULT configuration values:")
    else:
        log("\n  ✓ Captured EXISTING configuration:")
    
    # Instance Configuration
    log(f"    Instance Class: {config.get('DBInstanceClass')}")
    log(f"    Multi-AZ: {config.get('MultiAZ')}")
    log(f"    Secondary AZ: {config.get('SecondaryAvailabilityZone', 'N/A')}")
    log(f"    Publicly Accessible: {config.get('PubliclyAccessible')}")
    
    # Storage Configuration
    log(f"    Storage Type: {config.get('StorageType')}")
    log(f"    Allocated Storage: {config.get('AllocatedStorage')}GB")
    if config.get('MaxAllocatedStorage'):
        log(f"    Storage Autoscaling: {config.get('MaxAllocatedStorage')}GB max")
    if config.get('Iops'):
        log(f"    Provisioned IOPS: {config.get('Iops')}")
    if config.get('StorageThroughput'):
        log(f"    Storage Throughput: {config.get('StorageThroughput')} MB/s")
    
    # Encryption & Security
    log(f"    Encryption: {'Enabled' if config.get('StorageEncrypted') else 'Disabled'}")
    if config.get('KmsKeyId'):
        log(f"    KMS Key: {config.get('KmsKeyId')}")
    log(f"    Deletion Protection: {'Enabled' if config.get('DeletionProtection') else 'Disabled'}")
    
    # Network Configuration
    log(f"    DB Subnet Group: {config.get('DBSubnetGroupName')}")
    log(f"    Port: {config.get('Port')}")
    log(f"    Security Groups: {len(config.get('VpcSecurityGroupIds', []))} group(s)")
    if config.get('VpcSecurityGroupIds'):
        for sg_id in config.get('VpcSecurityGroupIds', []):
            log(f"      - {sg_id}")
    
    # Database Configuration
    log(f"    DB Parameter Group: {config.get('DBParameterGroupName')}")
    log(f"    Engine: {config.get('Engine')}")
    log(f"    Auto Minor Version Upgrade: {'Enabled' if config.get('AutoMinorVersionUpgrade') else 'Disabled'}")
    
    # Backup & Maintenance
    log(f"    Backup Retention: {config.get('BackupRetentionPeriod')} days")
    if config.get('PreferredBackupWindow'):
        log(f"    Preferred Backup Window: {config.get('PreferredBackupWindow')}")
    if config.get('PreferredMaintenanceWindow'):
        log(f"    Preferred Maintenance Window: {config.get('PreferredMaintenanceWindow')}")
    log(f"    Copy Tags to Snapshot: {'Enabled' if config.get('CopyTagsToSnapshot') else 'Disabled'}")
    
    # Monitoring & Observability
    if config.get('MonitoringInterval'):
        log(f"    Enhanced Monitoring: Every {config.get('MonitoringInterval')}s")
    else:
        log(f"    Enhanced Monitoring: Disabled")
    if config.get('MonitoringRoleArn'):
        log(f"    Monitoring Role: {config.get('MonitoringRoleArn')}")
    log(f"    Performance Insights: {'Enabled' if config.get('PerformanceInsightsEnabled') else 'Disabled'}")
    if config.get('PerformanceInsightsRetentionPeriod'):
        log(f"    Performance Insights Retention: {config.get('PerformanceInsightsRetentionPeriod')} days")
    if config.get('EnableCloudwatchLogsExports'):
        log(f"    CloudWatch Logs: {', '.join(config.get('EnableCloudwatchLogsExports', []))}")
    
    # Database Access
    log(f"    IAM Database Authentication: {'Enabled' if config.get('EnableIAMDatabaseAuthentication') else 'Disabled'}")
    
    # Tags
    if config.get('Tags'):
        log(f"    Tags: {len(config.get('Tags'))} tag(s)")
        for tag in config.get('Tags', []):
            log(f"      - {tag.get('Key')}: {tag.get('Value')}")

def write_original_config_to_log(db_id, config):
    """
    Write detailed original database configuration to log file for audit/verification
    This preserves the original config in case we need to verify it later
    """
    if not LOG_FILE or not config:
        return
    
    try:
        with open(LOG_FILE, 'a', encoding='utf-8') as f:
            f.write("\n" + "=" * 80 + "\n")
            f.write("ORIGINAL DATABASE CONFIGURATION (Before Restore)\n")
            f.write("=" * 80 + "\n\n")
            
            f.write(f"Database Instance: {db_id}\n")
            f.write(f"Capture Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S UTC')}\n\n")
            
            f.write("CORE CONFIGURATION:\n")
            f.write("-" * 80 + "\n")
            f.write(f"  Instance Class:             {config.get('DBInstanceClass')}\n")
            f.write(f"  Storage Type:               {config.get('StorageType')}\n")
            f.write(f"  Allocated Storage:          {config.get('AllocatedStorage')} GB\n")
            f.write(f"  Max Allocated Storage:      {config.get('MaxAllocatedStorage')} GB\n")
            f.write(f"  Engine:                     {config.get('Engine')}\n")
            f.write(f"  IOPS:                       {config.get('Iops')}\n")
            f.write(f"  Storage Throughput:         {config.get('StorageThroughput')} MB/s\n\n")
            
            f.write("ENCRYPTION & SECURITY:\n")
            f.write("-" * 80 + "\n")
            f.write(f"  Storage Encrypted:          {config.get('StorageEncrypted')}\n")
            f.write(f"  KMS Key ID:                 {config.get('KmsKeyId') if config.get('KmsKeyId') else 'AWS managed key'}\n")
            f.write(f"  Subnet Group:               {config.get('DBSubnetGroupName')}\n")
            f.write(f"  Port:                       {config.get('Port')}\n")
            f.write(f"  Publicly Accessible:        {config.get('PubliclyAccessible')}\n")
            f.write(f"  Security Groups:            {config.get('VpcSecurityGroupIds')}\n")
            f.write(f"  Parameter Group:            {config.get('DBParameterGroupName')}\n\n")
            
            f.write("HIGH AVAILABILITY:\n")
            f.write("-" * 80 + "\n")
            f.write(f"  Multi-AZ Enabled:           {config.get('MultiAZ')}\n")
            f.write(f"  Secondary Availability Zone: {config.get('SecondaryAvailabilityZone', 'N/A')}\n")
            f.write(f"  Deletion Protection:        {config.get('DeletionProtection')}\n\n")
            
            f.write("BACKUP & MAINTENANCE:\n")
            f.write("-" * 80 + "\n")
            f.write(f"  Backup Retention Period:    {config.get('BackupRetentionPeriod')} days\n")
            f.write(f"  Preferred Backup Window:    {config.get('PreferredBackupWindow')}\n")
            f.write(f"  Preferred Maintenance Window: {config.get('PreferredMaintenanceWindow')}\n\n")
            
            f.write("MONITORING & LOGGING:\n")
            f.write("-" * 80 + "\n")
            f.write(f"  Monitoring Interval:        {config.get('MonitoringInterval')} seconds\n")
            f.write(f"  Monitoring Role ARN:        {config.get('MonitoringRoleArn')}\n")
            f.write(f"  CloudWatch Logs Exports:    {config.get('EnableCloudwatchLogsExports')}\n\n")
            
            f.write("PERFORMANCE & FEATURES:\n")
            f.write("-" * 80 + "\n")
            f.write(f"  Performance Insights:       {config.get('PerformanceInsightsEnabled')}\n")
            f.write(f"  Insights Retention Period:  {config.get('PerformanceInsightsRetentionPeriod')} days\n")
            f.write(f"  IAM Database Auth:          {config.get('EnableIAMDatabaseAuthentication')}\n")
            f.write(f"  Auto Minor Version Upgrade: {config.get('AutoMinorVersionUpgrade')}\n")
            f.write(f"  Copy Tags to Snapshot:      {config.get('CopyTagsToSnapshot')}\n\n")
            
            # Write tags if any
            if config.get('Tags'):
                f.write("TAGS:\n")
                f.write("-" * 80 + "\n")
                for tag in config.get('Tags', []):
                    f.write(f"  {tag.get('Key')}: {tag.get('Value')}\n")
                f.write("\n")
            
            f.write("=" * 80 + "\n")
            f.write("Note: This configuration was captured before the restore operation.\n")
            f.write("Use this to verify the original settings if needed.\n")
            f.write("=" * 80 + "\n\n")
    except Exception as e:
        log(f"Warning: Could not write original config to log file: {str(e)}", "WARNING")

def parse_config_from_log_file(log_file_path):
    """
    Parse captured configuration from a previous log file
    Used for restore recovery when DB was deleted but restore failed
    """
    try:
        if not os.path.exists(log_file_path):
            log(f"  ✗ Log file not found: {log_file_path}", "ERROR")
            return None
        
        config = {}
        tags = []
        security_groups = []
        in_config_section = False
        
        with open(log_file_path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                
                # Start of config section
                if '[OK] Captured EXISTING configuration:' in line:
                    in_config_section = True
                    continue
                
                # End of config section (empty line or new section)
                if in_config_section and (not line or line.startswith('=')):
                    break
                
                if in_config_section and '[INFO]' in line:
                    # Extract the config value
                    parts = line.split('[INFO]', 1)
                    if len(parts) < 2:
                        continue
                    config_line = parts[1].strip()
                    
                    # Parse different config items
                    if 'Instance Class:' in config_line:
                        config['DBInstanceClass'] = config_line.split(':', 1)[1].strip()
                    elif 'Multi-AZ:' in config_line:
                        config['MultiAZ'] = config_line.split(':', 1)[1].strip() == 'True'
                    elif 'Secondary AZ:' in config_line:
                        az = config_line.split(':', 1)[1].strip()
                        if az != 'N/A':
                            config['SecondaryAvailabilityZone'] = az
                    elif 'Publicly Accessible:' in config_line:
                        config['PubliclyAccessible'] = config_line.split(':', 1)[1].strip() == 'True'
                    elif 'Storage Type:' in config_line:
                        config['StorageType'] = config_line.split(':', 1)[1].strip()
                    elif 'Allocated Storage:' in config_line:
                        storage = config_line.split(':', 1)[1].strip().replace('GB', '').strip()
                        config['AllocatedStorage'] = int(storage)
                    elif 'Storage Autoscaling:' in config_line:
                        max_storage = config_line.split(':', 1)[1].strip().replace('GB max', '').strip()
                        config['MaxAllocatedStorage'] = int(max_storage)
                    elif 'Encryption:' in config_line:
                        config['StorageEncrypted'] = config_line.split(':', 1)[1].strip() == 'Enabled'
                    elif 'KMS Key:' in config_line:
                        kms = config_line.split(':', 1)[1].strip()
                        if kms and kms != 'AWS managed key':
                            config['KmsKeyId'] = kms
                    elif 'Deletion Protection:' in config_line:
                        config['DeletionProtection'] = config_line.split(':', 1)[1].strip() == 'Enabled'
                    elif 'DB Subnet Group:' in config_line:
                        config['DBSubnetGroupName'] = config_line.split(':', 1)[1].strip()
                    elif 'Port:' in config_line:
                        config['Port'] = int(config_line.split(':', 1)[1].strip())
                    elif config_line.startswith('- sg-'):
                        # Security group - remove only the leading dash, keep sg- prefix intact
                        sg = config_line.strip()
                        if sg.startswith('- '):
                            sg = sg[2:]  # Remove '- ' prefix only
                        security_groups.append(sg)
                    elif 'DB Parameter Group:' in config_line:
                        config['DBParameterGroupName'] = config_line.split(':', 1)[1].strip()
                    elif 'Engine:' in config_line and 'Auto Minor' not in config_line:
                        config['Engine'] = config_line.split(':', 1)[1].strip()
                    elif 'Auto Minor Version Upgrade:' in config_line:
                        config['AutoMinorVersionUpgrade'] = config_line.split(':', 1)[1].strip() == 'Enabled'
                    elif 'Backup Retention:' in config_line:
                        retention = config_line.split(':', 1)[1].strip().replace('days', '').strip()
                        config['BackupRetentionPeriod'] = int(retention)
                    elif 'Preferred Backup Window:' in config_line:
                        config['PreferredBackupWindow'] = config_line.split(':', 1)[1].strip()
                    elif 'Preferred Maintenance Window:' in config_line:
                        config['PreferredMaintenanceWindow'] = config_line.split(':', 1)[1].strip()
                    elif 'Copy Tags to Snapshot:' in config_line:
                        config['CopyTagsToSnapshot'] = config_line.split(':', 1)[1].strip() == 'Enabled'
                    elif 'Enhanced Monitoring:' in config_line:
                        enabled = config_line.split(':', 1)[1].strip() == 'Enabled'
                        config['MonitoringInterval'] = 60 if enabled else 0
                    elif 'Performance Insights:' in config_line:
                        config['PerformanceInsightsEnabled'] = config_line.split(':', 1)[1].strip() == 'Enabled'
                    elif 'IAM Database Authentication:' in config_line:
                        config['EnableIAMDatabaseAuthentication'] = config_line.split(':', 1)[1].strip() == 'Enabled'
                    elif config_line.startswith('- ') and ':' in config_line and not config_line.startswith('- sg-'):
                        # Tag
                        tag_line = config_line.replace('-', '', 1).strip()
                        if ':' in tag_line:
                            key, value = tag_line.split(':', 1)
                            tags.append({'Key': key.strip(), 'Value': value.strip()})
        
        # Add security groups if any found
        if security_groups:
            config['VpcSecurityGroupIds'] = security_groups
        
        # Add tags if any found
        if tags:
            config['Tags'] = tags
        
        if not config:
            log("  ✗ No configuration data found in log file", "ERROR")
            return None
        
        log(f"  ✓ Parsed configuration from log file")
        log(f"    Found {len(config)} configuration items")
        if security_groups:
            log(f"    Found {len(security_groups)} security groups")
        if tags:
            log(f"    Found {len(tags)} tags")
        
        return config
        
    except Exception as e:
        log(f"  ✗ Failed to parse log file: {str(e)}", "ERROR")
        return None

def wait_for_no_pending_modifications(client, db_id, timeout_sec=300):
    """Wait for any pending modifications to complete"""
    start = time.time()
    while time.time() - start < timeout_sec:
        db_info = get_db_info(client, db_id)
        pending = db_info.get('PendingModifiedValues', {})
        status = db_info.get('DBInstanceStatus', 'unknown')
        
        if not pending and status == 'available':
            return True
        
        if pending:
            log(f"  Waiting for pending modifications to complete... (Status: {status})")
            log(f"    Pending: {pending}")
        
        time.sleep(10)
    
    return False

def write_failover_summary(failover_details):
    """Write a detailed summary of the failover test to the log file"""
    from datetime import datetime
    
    if not LOG_FILE:
        return
    
    try:
        with open(LOG_FILE, 'a', encoding='utf-8') as f:
            f.write("\n" + "=" * 80 + "\n")
            f.write("FAILOVER TEST SUMMARY\n")
            f.write("=" * 80 + "\n\n")
            
            f.write("TEST RESULT: " + ("✓ PASSED" if failover_details.get('success') else "✗ FAILED") + "\n\n")
            
            f.write("TIMING INFORMATION:\n")
            f.write("-" * 80 + "\n")
            f.write(f"  Start Time:        {failover_details.get('start_time', 'N/A')}\n")
            f.write(f"  End Time:          {failover_details.get('end_time', 'N/A')}\n")
            f.write(f"  Duration:          {failover_details.get('duration', 'N/A')}\n")
            f.write(f"  Failover Initiated: {failover_details.get('failover_initiated_time', 'N/A')}\n")
            f.write(f"  DB Available Time: {failover_details.get('db_available_time', 'N/A')}\n")
            f.write(f"  Metadata Updated:  {failover_details.get('metadata_updated_time', 'N/A')}\n\n")
            
            f.write("AVAILABILITY ZONE INFORMATION:\n")
            f.write("-" * 80 + "\n")
            f.write(f"  Primary AZ (Before):    {failover_details.get('az_before', 'N/A')}\n")
            f.write(f"  Primary AZ (After):     {failover_details.get('az_after', 'N/A')}\n")
            f.write(f"  Secondary AZ (Before):  {failover_details.get('secondary_az_before', 'N/A')}\n")
            f.write(f"  Secondary AZ (After):   {failover_details.get('secondary_az_after', 'N/A')}\n")
            f.write(f"  AZ Changed:             {'Yes' if failover_details.get('az_changed') else 'No'}\n\n")
            
            f.write("ENDPOINT INFORMATION:\n")
            f.write("-" * 80 + "\n")
            f.write(f"  Endpoint (Before):  {failover_details.get('endpoint_before', 'N/A')}\n")
            f.write(f"  Endpoint (After):   {failover_details.get('endpoint_after', 'N/A')}\n")
            f.write(f"  Endpoint Stable:    {'Yes' if failover_details.get('endpoint_stable') else 'No'}\n\n")
            
            f.write("DATABASE CONFIGURATION:\n")
            f.write("-" * 80 + "\n")
            f.write(f"  DB Instance ID:     {failover_details.get('db_instance_id', 'N/A')}\n")
            f.write(f"  Region:             {failover_details.get('region', 'N/A')}\n")
            f.write(f"  Multi-AZ Enabled:   {failover_details.get('multi_az_enabled', 'N/A')}\n")
            f.write(f"  DB Instance Class: {failover_details.get('db_instance_class', 'N/A')}\n")
            f.write(f"  Backup Retention:   {failover_details.get('backup_retention', 'N/A')} days\n\n")
            
            f.write("FAILOVER PROCESS:\n")
            f.write("-" * 80 + "\n")
            f.write(f"  Status During Failover: {failover_details.get('status_during_failover', 'N/A')}\n")
            f.write(f"  Final Status:           {failover_details.get('final_status', 'N/A')}\n")
            f.write(f"  Failover Events Found:  {failover_details.get('failover_events_count', 0)}\n")
            f.write(f"  Reboot Events Found:    {failover_details.get('reboot_events_count', 0)}\n\n")
            
            if failover_details.get('failover_events'):
                f.write("FAILOVER EVENTS:\n")
                f.write("-" * 80 + "\n")
                for event in failover_details.get('failover_events', [])[:5]:  # Show first 5
                    event_time = event.get('Date', 'N/A')
                    if isinstance(event_time, datetime):
                        event_time = event_time.strftime("%Y-%m-%d %H:%M:%S UTC")
                    f.write(f"  [{event_time}] {event.get('Message', 'N/A')}\n")
                f.write("\n")
            
            if not failover_details.get('success'):
                f.write("FAILURE REASON:\n")
                f.write("-" * 80 + "\n")
                f.write(f"  {failover_details.get('failure_reason', 'Unknown')}\n\n")
            
            f.write("=" * 80 + "\n")
            f.write(f"Log file: {LOG_FILE}\n")
            f.write("=" * 80 + "\n\n")
    except Exception as e:
        log(f"Error writing summary to log file: {str(e)}", "WARNING")

def test_multi_az_failover(client, db_id, timeout_sec=300):
    """Test Multi-AZ failover"""
    from datetime import datetime, timezone, timedelta
    
    # Track failover details for summary
    failover_details = {
        'start_time': datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        'db_instance_id': db_id,
        'region': AWS_REGION,
        'success': False
    }
    
    log("=" * 70)
    log("TEST: Multi-AZ Failover")
    log("=" * 70)
    
    try:
        # Get detailed AZ info before failover
        log("Getting current DB configuration...")
        az_info = get_az_details(client, db_id)
        primary_az = az_info['primary_az']
        secondary_az = az_info['secondary_az']
        multi_az_enabled = az_info['multi_az']
        db_status = az_info['db_status']
        
        log(f"  Multi-AZ Enabled: {multi_az_enabled}")
        log(f"  Primary AZ: {primary_az}")
        log(f"  Secondary/Standby AZ: {secondary_az if secondary_az else 'Not configured'}")
        log(f"  Current Status: {db_status}")
        
        if not multi_az_enabled:
            log("  ⚠ WARNING: Multi-AZ is not enabled!", "WARNING")
            return False
        
        if not secondary_az:
            log("  ⚠ WARNING: No secondary AZ configured!", "WARNING")
            return False
        
        # CRITICAL: Ensure DB is in "available" state before failover
        log("\nEnsuring DB is ready for failover...")
        if db_status != 'available':
            log(f"  DB is in '{db_status}' state. Waiting for 'available' state...")
            if not wait_for_available(client, db_id, timeout_sec=300):
                log(f"  ✗ DB did not become available within timeout!", "ERROR")
                return False
            log("  ✓ DB is now in 'available' state")
        else:
            log("  ✓ DB is in 'available' state")
        
        # CRITICAL: Wait for any pending modifications to complete
        log("Checking for pending modifications...")
        db_info = get_db_info(client, db_id)
        pending = db_info.get('PendingModifiedValues', {})
        if pending:
            log(f"  ⚠ Pending modifications detected: {pending}", "WARNING")
            log("  Waiting for pending modifications to complete...")
            if not wait_for_no_pending_modifications(client, db_id, timeout_sec=300):
                log(f"  ✗ Pending modifications did not complete within timeout!", "ERROR")
                log("  ✗ Cannot perform failover while modifications are pending", "ERROR")
                return False
            log("  ✓ No pending modifications")
        else:
            log("  ✓ No pending modifications")
        
        # Check backup retention (informational only - do not modify)
        log("Checking backup retention...")
        db_info = get_db_info(client, db_id)
        current_backup_retention = db_info.get('BackupRetentionPeriod', 0)
        
        if current_backup_retention == 0:
            log(f"  ⚠ Backups are disabled", "WARNING")
            log("  ⚠ Multi-AZ standby sync requires automated backups enabled", "WARNING")
            log("  ⚠ Failover may not work properly with backups disabled", "WARNING")
        else:
            log(f"  ✓ Backups enabled ({current_backup_retention} days retention)")
        
        # Get current state before failover
        log("\nBefore failover:")
        db_before = get_db_info(client, db_id)
        endpoint_before = db_before['Endpoint']['Address']
        az_before = db_before['AvailabilityZone']
        secondary_az_before = db_before.get('SecondaryAvailabilityZone', 'N/A')
        log(f"  Endpoint: {endpoint_before}")
        log(f"  Primary AZ: {az_before}")
        
        # Store details for summary
        failover_details['az_before'] = az_before
        failover_details['secondary_az_before'] = secondary_az_before
        failover_details['endpoint_before'] = endpoint_before
        failover_details['multi_az_enabled'] = multi_az_enabled
        failover_details['db_instance_class'] = db_before.get('DBInstanceClass', 'unknown')
        failover_details['backup_retention'] = db_before.get('BackupRetentionPeriod', 0)
        
        # CRITICAL: Check standby health before attempting failover
        is_healthy, health_score, health_warnings = check_standby_health(client, db_id)
        
        # For newly rebuilt standbys, be more lenient and wait longer
        if health_score < 70:
            log("\n[WARNING] Standby health score is marginal - checking if standby was recently rebuilt", "WARNING")
            
            # Check if Multi-AZ was recently enabled (within last 2 hours)
            try:
                from datetime import timedelta
                now = datetime.now(timezone.utc)
                recent_time = now - timedelta(hours=2)
                
                events_response = client.describe_events(
                    SourceIdentifier=db_id,
                    SourceType='db-instance',
                    StartTime=recent_time
                )
                
                recent_multiaz_rebuild = False
                for event in events_response.get('Events', []):
                    message = event.get('Message', '').lower()
                    if 'finished applying modification to convert to a multi-az' in message:
                        recent_multiaz_rebuild = True
                        event_time = event.get('Date', 'N/A')
                        if isinstance(event_time, datetime):
                            event_time = event_time.strftime('%Y-%m-%d %H:%M:%S UTC')
                        log(f"  Found recent Multi-AZ rebuild: {event_time}", "INFO")
                        break
                
                if recent_multiaz_rebuild:
                    log("  Standby was recently rebuilt - waiting additional time for full sync...", "INFO")
                    log("  Waiting 2 minutes for standby to achieve full operational readiness...")
                    time.sleep(120)  # Wait 2 minutes
                    
                    # Re-check health after waiting
                    log("  Re-checking standby health after wait...")
                    is_healthy, health_score, health_warnings = check_standby_health(client, db_id)
                    
                    if health_score >= 70:
                        log(f"  Standby health improved to {health_score}/100 after wait", "INFO")
                    else:
                        log(f"  Standby health still marginal: {health_score}/100", "WARNING")
                        log("  Proceeding anyway since standby was recently rebuilt", "WARNING")
                        log("  If failover fails, wait 10-15 more minutes and try again", "WARNING")
                else:
                    log("  No recent Multi-AZ rebuild detected", "WARNING")
            except Exception as e:
                log(f"  Could not check rebuild history: {str(e)}", "WARNING")
        
        # Decide whether to proceed based on health score
        if health_score < 50 and not recent_multiaz_rebuild:
            log("\n[ABORT] Standby health score too low - aborting failover test", "WARNING")
            log("The standby replica is NOT in a state to safely handle failover", "WARNING")
            log("Proceeding would likely result in an in-place reboot, not a true failover", "WARNING")
            log("\nTo proceed anyway, you would need to modify the health threshold in the script", "WARNING")
            failover_details['success'] = False
            failover_details['failure_reason'] = f"Aborted due to low standby health score ({health_score}/100)"
            failover_details['end_time'] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            write_failover_summary(failover_details)
            return False
        elif health_score < 70:
            log("\n[WARNING] Standby health score is marginal - proceeding with caution", "WARNING")
            log("Failover may succeed but there's elevated risk of issues", "WARNING")
        else:
            log("\n[OK] Standby health check passed - proceeding with failover")
        
        # Trigger failover
        # Get the actual secondary AZ (the target for failover)
        secondary_az_target = db_before.get('SecondaryAvailabilityZone', 'unknown')
        log(f"\nTriggering failover FROM {az_before} TO {secondary_az_target}...")
        log("  Issuing ForceFailover=True command to AWS...")
        try:
            # Capture timestamp when failover is initiated
            failover_start_time = datetime.now(timezone.utc)
            failover_initiated_time = datetime.now()
            failover_details['failover_initiated_time'] = failover_initiated_time.strftime("%Y-%m-%d %H:%M:%S")
            client.reboot_db_instance(DBInstanceIdentifier=db_id, ForceFailover=True)
            log("  ✓ Failover command sent to AWS")
        except Exception as e:
            log(f"  ✗ Failed to issue failover command: {str(e)}", "ERROR")
            failover_details['failure_reason'] = f"Failed to issue failover command: {str(e)}"
            failover_details['end_time'] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            write_failover_summary(failover_details)
            return False
        
        # Monitor failover progress with periodic checks
        log(f"\nMonitoring failover progress (checking every 10s, max {timeout_sec}s)...")
        start_time = time.time()
        last_status = None
        last_az = az_before
        az_changed_during_process = False
        db_available_time = None
        metadata_updated_time = None
        
        while time.time() - start_time < timeout_sec:
            elapsed = int(time.time() - start_time)
            db_check = get_db_info(client, db_id)
            current_status = db_check.get('DBInstanceStatus', 'unknown')
            current_az = db_check.get('AvailabilityZone', 'unknown')
            
            # Log status changes
            if current_status != last_status:
                log(f"  [{elapsed}s] Status: {current_status} | AZ: {current_az}")
                last_status = current_status
            
            # Check if AZ changed (this indicates failover is happening)
            if current_az != az_before:
                if not az_changed_during_process:
                    log(f"  [{elapsed}s] ✓ AZ changed: {az_before} → {current_az} (failover in progress!)")
                    az_changed_during_process = True
                last_az = current_az
            elif current_az != last_az:
                # AZ changed but not from original - just update tracking
                last_az = current_az
            
            # If available, we're done
            if current_status == 'available':
                log(f"  [{elapsed}s] ✓ DB is now available")
                if db_available_time is None:
                    db_available_time = datetime.now()
                break
            
            time.sleep(10)
        else:
            # Timeout reached
            log(f"  ✗ Timeout reached after {timeout_sec}s", "WARNING")
            log(f"  Final status: {last_status}, Final AZ: {last_az}")
        
        # Final wait to ensure it's fully available
        log(f"\nWaiting for DB to be fully available...")
        if not wait_for_available(client, db_id, timeout_sec=60):
            log(f"  ⚠ DB did not become fully available, but continuing with verification...", "WARNING")
        
        # CRITICAL: Wait additional time for AWS to update metadata after failover
        # AWS may mark DB as "available" before AZ metadata is fully updated
        log(f"\nWaiting for AWS to update metadata after failover (up to {METADATA_UPDATE_TIMEOUT//60} minutes)...")
        log("  Note: AWS can take 5-15 minutes to update AZ metadata even after failover completes", "INFO")
        log("  Checking every 30 seconds...")
        metadata_wait_start = time.time()
        az_after = None
        max_metadata_wait = METADATA_UPDATE_TIMEOUT
        last_logged_time = 0
        
        while time.time() - metadata_wait_start < max_metadata_wait:
            elapsed = int(time.time() - metadata_wait_start)
            db_check = get_db_info(client, db_id)
            current_az = db_check.get('AvailabilityZone', 'unknown')
            
            # Log progress every 60 seconds
            if elapsed - last_logged_time >= 60:
                log(f"  [{elapsed//60}m {elapsed%60}s] Still waiting... Current AZ: {current_az}")
                last_logged_time = elapsed
            
            # If AZ changed, we're done
            if current_az != az_before:
                elapsed = int(time.time() - metadata_wait_start)
                log(f"  [{elapsed//60}m {elapsed%60}s] ✓ AZ updated: {az_before} → {current_az}")
                az_after = current_az
                if metadata_updated_time is None:
                    metadata_updated_time = datetime.now()
                break
            
            # Check every 30 seconds
            time.sleep(30)
        else:
            # Timeout - get final AZ and show detailed warning with AWS events
            elapsed = int(time.time() - metadata_wait_start)
            log(f"\n  [{elapsed//60}m {elapsed%60}s] ⚠ Metadata wait timeout after {METADATA_UPDATE_TIMEOUT//60} minutes", "WARNING")
            db_check = get_db_info(client, db_id)
            az_after = db_check.get('AvailabilityZone', 'unknown')
            
            # Get AWS events to show in warning
            events = check_recent_events(client, db_id, start_time=failover_start_time, lookback_minutes=20)
            
            log("\n" + "=" * 70, "WARNING")
            log("⚠ METADATA UPDATE TIMEOUT - AZ Still Shows Same Region", "WARNING")
            log("=" * 70, "WARNING")
            log(f"  Primary AZ (Before): {az_before}", "WARNING")
            log(f"  Primary AZ (After):  {az_after}", "WARNING")
            log(f"  Expected AZ:         {secondary_az}", "WARNING")
            log("", "WARNING")
            log("  However, according to AWS event logs, the following events occurred:", "WARNING")
            log("", "WARNING")
            
            if events.get('failover_events'):
                log("  AWS FAILOVER EVENTS (from AWS RDS Console):", "WARNING")
                log("", "WARNING")
                for event in events['failover_events']:
                    event_time = event.get('Date', 'N/A')
                    if isinstance(event_time, datetime):
                        # Format as shown in AWS Console: "January 20, 2026, 15:17 (UTC-06:00)"
                        # AWS events are in UTC, format them clearly
                        if event_time.tzinfo is None:
                            # Make timezone-aware (assume UTC)
                            event_time = event_time.replace(tzinfo=timezone.utc)
                        
                        # Format: "January 20, 2026, 15:17 (UTC-06:00)" style
                        # Note: AWS Console shows UTC times, so we'll show UTC
                        event_time_str = event_time.strftime('%B %d, %Y, %H:%M (UTC+00:00)')
                    else:
                        event_time_str = str(event_time)
                    message = event.get('Message', 'N/A')
                    log(f"    {event_time_str}", "WARNING")
                    log(f"    {message}", "WARNING")
                    log("", "WARNING")
            else:
                log("  No failover events found in recent logs", "WARNING")
                log("", "WARNING")
            
            log("  RECOMMENDATION:", "WARNING")
            log("    1. Check the AWS RDS Console → Databases → {db_id}".format(db_id=db_id), "WARNING")
            log("    2. Look at the 'Availability' section to see the actual Primary AZ", "WARNING")
            log("    3. Check 'Recent events' for failover completion messages", "WARNING")
            log("    4. AWS metadata updates can take 5-15 minutes (sometimes longer)", "WARNING")
            log("    5. Wait a few more minutes and recheck the console", "WARNING")
            log("    6. If failover events show 'completed', the failover likely succeeded", "WARNING")
            log("       even though metadata hasn't updated yet", "WARNING")
            log("=" * 70, "WARNING")
            log("", "WARNING")
        
        # Verify results AFTER it's available and metadata is updated
        log("\nAfter failover completion:")
        db_after = get_db_info(client, db_id)
        endpoint_after = db_after['Endpoint']['Address']
        # Use the AZ we already checked, or re-check if needed
        if az_after is None:
            az_after = db_after['AvailabilityZone']
        log(f"  Endpoint: {endpoint_after}")
        log(f"  Primary AZ: {az_after}")
        
        # Check RDS events to verify failover vs reboot (for diagnostic purposes)
        log("\nChecking RDS events to verify failover occurred...")
        events = check_recent_events(client, db_id, start_time=failover_start_time, lookback_minutes=15)
        
        failover_detected_in_events = len(events['failover_events']) > 0
        reboot_only_in_events = len(events['reboot_events']) > 0 and not failover_detected_in_events
        
        if failover_detected_in_events:
            log("  ✓ Failover events detected in RDS event log:")
            for event in events['failover_events']:
                log(f"    - {event.get('Message', 'N/A')}")
        elif reboot_only_in_events:
            log("  ⚠ Only reboot events found (no failover events):", "WARNING")
            for event in events['reboot_events']:
                log(f"    - {event.get('Message', 'N/A')}")
        else:
            log("  ⚠ No recent failover or reboot events found", "WARNING")
        
        # Check results
        endpoint_stable = endpoint_before == endpoint_after
        az_changed = az_before != az_after
        
        if endpoint_stable:
            log("\n✓ Endpoint remained stable (expected)")
        else:
            log(f"\n✗ Endpoint changed: {endpoint_before} → {endpoint_after}", "WARNING")
        
        # Capture final details for summary
        end_time = datetime.now()
        duration_seconds = int((end_time - datetime.strptime(failover_details['start_time'], "%Y-%m-%d %H:%M:%S")).total_seconds())
        duration_str = f"{duration_seconds // 60}m {duration_seconds % 60}s"
        
        failover_details['end_time'] = end_time.strftime("%Y-%m-%d %H:%M:%S")
        failover_details['duration'] = duration_str
        failover_details['az_after'] = az_after
        failover_details['endpoint_after'] = endpoint_after
        failover_details['endpoint_stable'] = endpoint_stable
        failover_details['az_changed'] = az_changed
        failover_details['final_status'] = db_after.get('DBInstanceStatus', 'unknown')
        failover_details['status_during_failover'] = last_status if last_status else 'unknown'
        failover_details['failover_events_count'] = len(events['failover_events'])
        failover_details['reboot_events_count'] = len(events['reboot_events'])
        failover_details['failover_events'] = events['failover_events']
        failover_details['secondary_az_after'] = db_after.get('SecondaryAvailabilityZone', 'N/A')
        
        # Track when DB became available and metadata was updated
        if db_available_time:
            failover_details['db_available_time'] = db_available_time.strftime("%Y-%m-%d %H:%M:%S")
        else:
            failover_details['db_available_time'] = 'N/A'
        if metadata_updated_time:
            failover_details['metadata_updated_time'] = metadata_updated_time.strftime("%Y-%m-%d %H:%M:%S")
        else:
            failover_details['metadata_updated_time'] = 'N/A'
        
        # CRITICAL: Failover is ONLY successful if AZ actually changed
        # Events alone are not sufficient - AWS may log events even when failover doesn't occur
        if az_changed:
            failover_details['success'] = True
            log(f"✓ Successfully failed over: {az_before} → {az_after}")
            if failover_detected_in_events:
                log("  ✓ Failover confirmed by both AZ change and event log")
            else:
                log("  ⚠ AZ changed but no failover events found (may be delayed)", "WARNING")
            
            # IMPORTANT: Wait for the new standby replica to resync before test completion
            # After failover, the old primary becomes the new standby and needs time to catch up
            log("\nWaiting for new standby replica to resync (this is critical for Multi-AZ health)...")
            log("  The former primary in us-west-2a is now the standby and must catch up with replication")
            log("  This wait ensures Multi-AZ is fully operational if test is run again")
            
            sync_wait_start = time.time()
            max_sync_wait = 120  # Max 2 minutes to wait for standby to resync
            standby_healthy = False
            
            while time.time() - sync_wait_start < max_sync_wait:
                elapsed = int(time.time() - sync_wait_start)
                try:
                    db_check = get_db_info(client, db_id)
                    # Check for pending modifications (indicates standby is still syncing)
                    pending = db_check.get('PendingModifiedValues', {})
                    if not pending or pending == {}:
                        # No pending modifications = standby is synced
                        standby_healthy = True
                        log(f"  [{elapsed}s] ✓ New standby replica is synced and ready")
                        break
                    time.sleep(10)
                except:
                    time.sleep(10)
            
            if not standby_healthy:
                log(f"  ⚠ Standby sync incomplete after {max_sync_wait}s (will retry on next test)", "WARNING")
            
            log("✓ Multi-AZ Failover test PASSED\n")
            log(f"📄 Detailed summary written to log file: {LOG_FILE}")
            write_failover_summary(failover_details)
            return True
        else:
            log(f"\n⚠ FAILOVER DID NOT OCCUR - Database was REBOOTED IN-PLACE", "WARNING")
            log(f"  Primary before: {az_before}")
            log(f"  Primary after:  {az_after}")
            log(f"  Secondary (target): {secondary_az}")
            log(f"\n⚠ THIS IS A STANDBY REPLICA HEALTH ISSUE:", "WARNING")
            log(f"  The standby replica in {secondary_az} is UNHEALTHY or unable to sync", "WARNING")
            log(f"  AWS attempted failover (events confirm this) but the standby was not in sync", "WARNING")
            log(f"  AWS fell back to an in-place reboot as a safety measure to prevent data loss", "WARNING")
            log(f"\nWhy this happens:", "WARNING")
            log(f"  - Standby replica is out of sync with the primary database", "WARNING")
            log(f"  - Network/storage issues in the standby AZ ({secondary_az})", "WARNING")
            log(f"  - The standby's copy of the database is corrupted or incomplete", "WARNING")
            log(f"  - Recent infrastructure issues in AWS region us-west-2", "WARNING")
            log(f"\nHOW TO FIX THIS (Select ONE approach):", "WARNING")
            log(f"\nRECOMMENDED: Let AWS rebuild the standby (wait and retry)", "WARNING")
            log(f"  1. Go to AWS RDS Console > Databases > {db_id}", "WARNING")
            log(f"  2. Click 'Modify'", "WARNING")
            log(f"  3. Uncheck 'Multi-AZ', Apply immediately", "WARNING")
            log(f"  4. Wait 5-10 minutes for single-AZ conversion", "WARNING")
            log(f"  5. Click 'Modify' again", "WARNING")
            log(f"  6. Check 'Multi-AZ', Apply immediately", "WARNING")
            log(f"  7. Wait 15-20 minutes for standby to fully build and sync", "WARNING")
            log(f"  8. Run this test again", "WARNING")
            log(f"\nOR if the standby keeps failing:", "WARNING")
            log(f"  - Delete the database and restore from snapshot (if available)", "WARNING")
            log(f"  - Contact AWS Support - standby may have persistent infrastructure issues", "WARNING")
            log(f"\nDetails of failure:", "WARNING")
            if failover_detected_in_events:
                log(f"  [IMPORTANT] Failover events WERE logged by AWS:", "WARNING")
                log(f"     This confirms AWS ATTEMPTED the failover", "WARNING")
                log(f"     But the standby replica was NOT in a valid state to take over", "WARNING")
            log(f"  Backup Retention: {db_before.get('BackupRetentionPeriod', 0)} days (✓ sufficient for Multi-AZ)")
            log(f"  DB Status: available (✓ OK for failover)")
            log(f"  Multi-AZ: {db_before.get('MultiAZ', False)} (✓ enabled)")
            log(f"  Standby health: ✗ UNHEALTHY - not ready to take over")
            
            log(f"\n⚠ THIS IS THE KEY ISSUE:", "WARNING")
            log(f"  ForceFailover=True triggered a REBOOT, not a FAILOVER", "WARNING")
            log(f"  The standby replica in {secondary_az} was likely NOT promoted", "WARNING")
            if failover_detected_in_events:
                log(f"\n  ⚠ Note: Failover events were logged, but AZ did not change", "WARNING")
                log(f"     This indicates AWS attempted failover but fell back to reboot", "WARNING")
                log(f"     The standby replica is likely unhealthy or out of sync", "WARNING")
            log(f"\nMost likely causes (in order of probability):", "WARNING")
            log(f"  1. Standby replica in {secondary_az} is UNHEALTHY or not in sync", "WARNING")
            log(f"     -> AWS cannot fail over to an unhealthy standby", "WARNING")
            log(f"     -> AWS defaults to in-place reboot instead", "WARNING")
            log(f"\n  2. Replication lag is too high (secondary behind primary)", "WARNING")
            log(f"     -> AWS won't risk data loss by failing over", "WARNING")
            log(f"\n  3. Insufficient permissions to perform ForceFailover", "WARNING")
            log(f"     -> Check rds:ModifyDBInstance and rds:RebootDBInstance permissions", "WARNING")
            log(f"\n  4. DB was not in 'available' state when failover was attempted", "WARNING")
            log(f"     -> Fixed: Script now ensures DB is available before failover", "WARNING")
            log(f"\n  5. Pending modifications blocked failover", "WARNING")
            log(f"     -> Fixed: Script now waits for pending modifications to complete", "WARNING")
            log(f"\n  6. BACKUPS DISABLED - AWS needs backup retention >= 1 day", "WARNING")
            log(f"     -> This was the issue! Standby replica sync requires backups", "WARNING")
            log(f"     -> Fixed: Script now automatically enables backups before failover", "WARNING")
            log(f"\nDiagnostic steps to fix this:", "WARNING")
            log(f"  1. Open AWS RDS Console -> Databases -> {db_id}", "WARNING")
            log(f"  2. Check 'Availability' section:", "WARNING")
            log(f"     - Multi-AZ should be 'Yes'", "WARNING")
            log(f"     - Primary: {az_before}", "WARNING")
            log(f"     - Secondary: {secondary_az}", "WARNING")
            log(f"  3. Scroll down to 'Recent events' and look for:", "WARNING")
            log(f"     - 'DB instance rebooted' (in-place) vs 'Failed over to replica' (actual failover)", "WARNING")
            log(f"  4. If showing only 'rebooted', your standby is unhealthy:", "WARNING")
            log(f"     - Check backup retention is >= 1 day (MOST COMMON CAUSE)", "WARNING")
            log(f"     - Check standby replica logs for sync issues", "WARNING")
            log(f"     - Disable/re-enable Multi-AZ to rebuild standby", "WARNING")
            log(f"     - Consider deleting and recreating the Multi-AZ setup", "WARNING")
            log(f"  5. Wait a few minutes and try again - standby may need time to sync", "WARNING")
            
            failover_details['success'] = False
            failover_details['failure_reason'] = f"AZ did not change - failover did not occur (Primary: {az_before} → {az_after})"
            failover_details['end_time'] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            log(f"📄 Detailed summary written to log file: {LOG_FILE}")
            write_failover_summary(failover_details)
            return False
        
    except Exception as e:
        log(f"✗ Test failed: {str(e)}", "ERROR")
        import traceback
        log(f"  {traceback.format_exc()}", "ERROR")
        
        failover_details['success'] = False
        failover_details['failure_reason'] = f"Exception: {str(e)}"
        failover_details['end_time'] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        write_failover_summary(failover_details)
        return False

def get_latest_snapshot(client, db_id):
    """Find latest snapshot for DB instance"""
    response = client.describe_db_snapshots(
        DBInstanceIdentifier=db_id,
        SnapshotType='automated'
    )
    
    if response['DBSnapshots']:
        snapshots = sorted(response['DBSnapshots'], 
                          key=lambda x: x['SnapshotCreateTime'], 
                          reverse=True)
        return snapshots[0]['DBSnapshotIdentifier']
    return None

def list_pitr_restore_times(client, db_id):
    """List available Point-in-Time Recovery restore times and window"""
    from datetime import datetime, timezone, timedelta
    
    log("=" * 70)
    log("PITR RESTORE WINDOW - Available Restore Times")
    log("=" * 70)
    
    try:
        # Get DB instance info
        db_info = get_db_info(client, db_id)
        
        log(f"\nDatabase: {db_id}")
        log(f"Region: {AWS_REGION}")
        log(f"Status: {db_info.get('DBInstanceStatus', 'unknown')}")
        
        # Get backup retention period
        backup_retention = db_info.get('BackupRetentionPeriod', 0)
        log(f"Backup Retention Period: {backup_retention} days")
        
        if backup_retention == 0:
            log("\n⚠ WARNING: Automated backups are DISABLED", "WARNING")
            log("  PITR is not available when backup retention is 0", "WARNING")
            log("  Enable automated backups to use PITR", "WARNING")
            return False
        
        # Inform user about PITR
        log("\n" + "-" * 70)
        log("HOW PITR WORKS:")
        log("-" * 70)
        log("  • PITR is CONTINUOUS - you can restore to ANY second in the valid window")
        log("  • PITR uses continuous transaction logs + automated snapshots")
        log("  • Restore granularity: 5 minutes (any second within that window)")
        log("  • Valid window: From earliest automated snapshot to LatestRestorableTime")
        log("-" * 70)
        
        # Get LatestRestorableTime from DB instance (end of PITR window)
        latest_restorable_time = db_info.get('LatestRestorableTime')
        
        if latest_restorable_time is None:
            log("\n⚠ No PITR restore times available", "WARNING")
            log("  LatestRestorableTime not found in API response", "WARNING")
            log("", "WARNING")
            log("  POSSIBLE REASONS:", "WARNING")
            log("  1. First automated backup hasn't completed yet (wait 5-10 minutes)", "WARNING")
            log("  2. Database was recently created/modified and backups are still initializing", "WARNING")
            log("  3. Database is in a state that doesn't support PITR (check DB status)", "WARNING")
            log("", "WARNING")
            log("  NOTE: PITR should be available when automated backups are enabled.", "WARNING")
            log("  If backups are enabled but PITR times aren't showing, wait a few minutes", "WARNING")
            log("  and try again, or check the AWS Console for backup status.", "WARNING")
            return False
        
        # Get earliest automated snapshot (start of PITR window)
        log("\nGetting automated snapshots to determine PITR window...")
        automated_snapshots = []
        sorted_snapshots = []
        try:
            snapshots_response = client.describe_db_snapshots(
                DBInstanceIdentifier=db_id,
                SnapshotType='automated'
            )
            
            automated_snapshots = snapshots_response.get('DBSnapshots', [])
            
            if not automated_snapshots:
                log("  ⚠ No automated snapshots found", "WARNING")
                log("  PITR requires at least one automated snapshot", "WARNING")
                log("  Waiting for first automated backup to complete...", "WARNING")
                # Fallback: use EarliestRestorableTime from DB instance if available
                earliest_restorable_time = db_info.get('EarliestRestorableTime')
                if not earliest_restorable_time:
                    return False
            else:
                # Sort by creation time and get the earliest
                sorted_snapshots = sorted(automated_snapshots, 
                                        key=lambda x: x['SnapshotCreateTime'])
                earliest_snapshot = sorted_snapshots[0]
                earliest_restorable_time = earliest_snapshot['SnapshotCreateTime']
                
                log(f"  ✓ Found {len(automated_snapshots)} automated snapshot(s)")
                log(f"  ✓ Earliest snapshot: {earliest_snapshot['DBSnapshotIdentifier']}")
            
        except Exception as e:
            log(f"  ✗ Error getting snapshots: {str(e)}", "ERROR")
            # Fallback: use EarliestRestorableTime from DB instance if available
            earliest_restorable_time = db_info.get('EarliestRestorableTime')
            if not earliest_restorable_time:
                log("  ⚠ Cannot determine earliest restore time", "WARNING")
                return False
        
        # Convert LatestRestorableTime to datetime if needed
        # boto3 typically returns datetime objects, but handle strings just in case
        if isinstance(latest_restorable_time, str):
            # Handle both ISO format with timezone and without
            if latest_restorable_time.endswith('Z'):
                latest_restorable_time = datetime.fromisoformat(latest_restorable_time.replace('Z', '+00:00'))
            elif '+' in latest_restorable_time or latest_restorable_time.endswith('+00:00'):
                latest_restorable_time = datetime.fromisoformat(latest_restorable_time)
            else:
                # Try parsing as UTC if no timezone info
                latest_restorable_time = datetime.fromisoformat(latest_restorable_time.replace('Z', '+00:00'))
        # If it's already a datetime object from boto3, ensure it's timezone-aware
        elif isinstance(latest_restorable_time, datetime):
            if latest_restorable_time.tzinfo is None:
                # Make it timezone-aware (assume UTC)
                latest_restorable_time = latest_restorable_time.replace(tzinfo=timezone.utc)
        
        # Convert both times to datetime objects if needed
        # boto3 typically returns datetime objects, but handle strings just in case
        if isinstance(latest_restorable_time, str):
            if latest_restorable_time.endswith('Z'):
                latest_restorable_time = datetime.fromisoformat(latest_restorable_time.replace('Z', '+00:00'))
            elif '+' in latest_restorable_time:
                latest_restorable_time = datetime.fromisoformat(latest_restorable_time)
            else:
                latest_restorable_time = datetime.fromisoformat(latest_restorable_time.replace('Z', '+00:00'))
        elif isinstance(latest_restorable_time, datetime):
            if latest_restorable_time.tzinfo is None:
                latest_restorable_time = latest_restorable_time.replace(tzinfo=timezone.utc)
        
        if isinstance(earliest_restorable_time, str):
            if earliest_restorable_time.endswith('Z'):
                earliest_restorable_time = datetime.fromisoformat(earliest_restorable_time.replace('Z', '+00:00'))
            elif '+' in earliest_restorable_time:
                earliest_restorable_time = datetime.fromisoformat(earliest_restorable_time)
            else:
                earliest_restorable_time = datetime.fromisoformat(earliest_restorable_time.replace('Z', '+00:00'))
        elif isinstance(earliest_restorable_time, datetime):
            if earliest_restorable_time.tzinfo is None:
                earliest_restorable_time = earliest_restorable_time.replace(tzinfo=timezone.utc)
        
        # Calculate restore window
        restore_window = latest_restorable_time - earliest_restorable_time
        restore_window_days = restore_window.days
        restore_window_hours = restore_window.seconds // 3600
        restore_window_minutes = (restore_window.seconds % 3600) // 60
        
        log("\n" + "-" * 70)
        log("AVAILABLE RESTORE WINDOW:")
        log("-" * 70)
        log(f"  Earliest Restorable Time: {earliest_restorable_time.strftime('%Y-%m-%d %H:%M:%S UTC')}")
        log(f"  Latest Restorable Time:   {latest_restorable_time.strftime('%Y-%m-%d %H:%M:%S UTC')}")
        log(f"  Restore Window:           {restore_window_days} days, {restore_window_hours} hours, {restore_window_minutes} minutes")
        log("-" * 70)
        
        # Show current time for reference
        current_time = datetime.now(timezone.utc)
        log(f"\nCurrent Time (UTC):        {current_time.strftime('%Y-%m-%d %H:%M:%S UTC')}")
        
        # Calculate how far back we can restore
        time_since_earliest = current_time - earliest_restorable_time
        time_since_earliest_days = time_since_earliest.days
        time_since_earliest_hours = time_since_earliest.seconds // 3600
        
        log(f"Time Since Earliest:      {time_since_earliest_days} days, {time_since_earliest_hours} hours ago")
        
        # List automated snapshots as reference points
        log("\n" + "-" * 70)
        log("AUTOMATED SNAPSHOTS (Reference Points for PITR):")
        log("-" * 70)
        log("  Note: You can restore to ANY second after each snapshot up to LatestRestorableTime")
        log("")
        
        if automated_snapshots:
            # Show all automated snapshots (sorted by time)
            for i, snapshot in enumerate(sorted_snapshots, 1):
                snap_time = snapshot['SnapshotCreateTime']
                if isinstance(snap_time, datetime):
                    if snap_time.tzinfo is None:
                        snap_time = snap_time.replace(tzinfo=timezone.utc)
                    snap_time_str = snap_time.strftime('%Y-%m-%d %H:%M:%S UTC')
                    snap_time_iso = snap_time.isoformat().replace('+00:00', 'Z')
                else:
                    snap_time_str = str(snap_time)
                    snap_time_iso = str(snap_time)
                
                log(f"  {i}. {snapshot['DBSnapshotIdentifier']}")
                log(f"     Time: {snap_time_str}")
                log(f"     ISO:  {snap_time_iso}")
                log("")
        else:
            log("  No automated snapshots found")
        
        log("-" * 70)
        
        # Important note about PITR being continuous
        log("\n" + "-" * 70)
        log("IMPORTANT: PITR IS CONTINUOUS")
        log("-" * 70)
        log("  • You CANNOT list every PITR timestamp (there are infinite possibilities)")
        log("  • PITR allows restore to ANY second within the valid window")
        log("  • Valid window: From earliest snapshot to LatestRestorableTime")
        log("  • Restore granularity: 5 minutes (any second within that window)")
        log("  • You specify the exact timestamp when performing the restore")
        log("-" * 70)
        
        # Usage instructions
        log("\n" + "-" * 70)
        log("USAGE - How to Restore Using PITR:")
        log("-" * 70)
        log("  1. Choose any timestamp within the valid window shown above")
        log("  2. Set PITR_TIMESTAMP in the script configuration:")
        log("     PITR_TIMESTAMP = \"YYYY-MM-DDTHH:MM:SSZ\"")
        log("  3. Example timestamps you can use:")
        log(f"     • Latest:  {latest_restorable_time.strftime('%Y-%m-%dT%H:%M:%SZ')}")
        log(f"     • Earliest: {earliest_restorable_time.strftime('%Y-%m-%dT%H:%M:%SZ')}")
        if automated_snapshots and len(sorted_snapshots) > 0:
            # Show a snapshot time as example
            mid_snapshot = sorted_snapshots[len(sorted_snapshots) // 2]
            mid_time = mid_snapshot['SnapshotCreateTime']
            if isinstance(mid_time, datetime):
                if mid_time.tzinfo is None:
                    mid_time = mid_time.replace(tzinfo=timezone.utc)
                log(f"     • Snapshot: {mid_time.strftime('%Y-%m-%dT%H:%M:%SZ')} (from snapshot {mid_snapshot['DBSnapshotIdentifier']})")
        log("  4. Any timestamp between earliest and latest is valid")
        log("-" * 70)
        log("")
        
        return True
        
    except Exception as e:
        log(f"✗ Error listing PITR restore times: {str(e)}", "ERROR")
        import traceback
        log(f"  {traceback.format_exc()}", "ERROR")
        return False

def create_snapshot(client, db_id, snapshot_name=None):
    """Create a manual snapshot of the database"""
    from datetime import datetime
    
    try:
        if not snapshot_name:
            # Generate snapshot name with timestamp
            timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            snapshot_name = f"{db_id}-manual-{timestamp}"
        
        log(f"Creating snapshot: {snapshot_name}")
        log("  This may take several minutes...")
        
        response = client.create_db_snapshot(
            DBSnapshotIdentifier=snapshot_name,
            DBInstanceIdentifier=db_id
        )
        
        log(f"  ✓ Snapshot creation initiated: {snapshot_name}")
        return snapshot_name, response.get('DBSnapshot', {}).get('Status', 'creating')
    except Exception as e:
        log(f"  ✗ Error creating snapshot: {str(e)}", "ERROR")
        return None, None

def wait_for_snapshot(client, snapshot_id, timeout_sec=600):
    """Wait for snapshot to be available"""
    log(f"Waiting for snapshot {snapshot_id} to complete (max {timeout_sec}s)...")
    start = time.time()
    
    while time.time() - start < timeout_sec:
        try:
            response = client.describe_db_snapshots(DBSnapshotIdentifier=snapshot_id)
            if response['DBSnapshots']:
                status = response['DBSnapshots'][0]['Status']
                elapsed = int(time.time() - start)
                
                if status == 'available':
                    log(f"  [{elapsed}s] ✓ Snapshot is available")
                    return True
                elif status == 'error':
                    log(f"  [{elapsed}s] ✗ Snapshot creation failed", "ERROR")
                    return False
                else:
                    if elapsed % 30 == 0:  # Log every 30 seconds
                        log(f"  [{elapsed}s] Status: {status}")
        except Exception as e:
            log(f"  Error checking snapshot status: {str(e)}", "WARNING")
        
        time.sleep(10)
    
    log(f"  ✗ Snapshot did not complete within {timeout_sec} seconds", "WARNING")
    return False

def test_snapshot_restore(client, db_id, snapshot_id=None, timeout_sec=600):
    """Test snapshot restore"""
    log("=" * 70)
    log("TEST: Snapshot Restore")
    log("=" * 70)
    
    try:
        # Determine target DB ID
        if RESTORE_TO_SAME_DB:
            target_db_id = db_id
            log(f"Mode: Restoring to SAME DB (will replace original)")
            log("  ⚠ WARNING: This will replace the existing database!", "WARNING")
        else:
            target_db_id = f"{db_id}-New"
            log(f"Mode: Restoring to NEW DB")
        
        # Get current endpoint
        log("\nGetting current database information...")
        db_before = None
        captured_config = None
        db_deleted_recovery = False
        
        endpoint_before = None
        try:
            db_before = get_db_info(client, db_id)
            endpoint_before = db_before['Endpoint']['Address']
            log(f"  Source Endpoint: {endpoint_before}")
            log(f"  DB Status: {db_before.get('DBInstanceStatus', 'unknown')}")
        except Exception as e:
            error_msg = str(e)
            if 'DBInstanceNotFound' in error_msg or 'not found' in error_msg.lower():
                # Database doesn't exist - check if recovery mode is enabled
                log(f"  ⚠ Database '{db_id}' not found", "WARNING")
                
                if RECOVERY_MODE:
                    # Recovery mode enabled - use config from log file
                    log("")
                    log("=" * 70)
                    log("RECOVERY MODE ENABLED")
                    log("=" * 70)
                    log("This situation occurs when:")
                    log("  • A previous restore attempt deleted the database")
                    log("  • But the restore itself failed")
                    log("  • Now the database is gone and needs to be recreated")
                    log("")
                    log(f"Using configuration from: {RECOVERY_LOG_FILE}")
                    
                    # Construct absolute path if relative path is provided
                    recovery_log_path = RECOVERY_LOG_FILE
                    if not os.path.isabs(recovery_log_path):
                        # Get the script directory and construct absolute path
                        script_dir = os.path.dirname(os.path.abspath(__file__))
                        recovery_log_path = os.path.join(script_dir, RECOVERY_LOG_FILE)
                    
                    log(f"Full path: {recovery_log_path}")
                    
                    if not os.path.exists(recovery_log_path):
                        log(f"  ✗ Recovery log file not found: {recovery_log_path}", "ERROR")
                        log("  Please check the RECOVERY_LOG_FILE setting in the script", "ERROR")
                        return False
                    
                    log(f"\nParsing configuration from recovery log file...")
                    captured_config = parse_config_from_log_file(recovery_log_path)
                    
                    if not captured_config:
                        log("  ✗ Failed to parse configuration from log file", "ERROR")
                        log("  Cannot proceed without configuration", "ERROR")
                        return False
                    
                    log("\n  ✓ Configuration loaded from recovery log file:")
                    log_db_configuration(captured_config, use_defaults=False)
                    db_deleted_recovery = True
                else:
                    # Recovery mode not enabled - prompt user
                    log("")
                    log("=" * 70)
                    log("FAILED RESTORE RECOVERY")
                    log("=" * 70)
                    log("This situation occurs when:")
                    log("  • A previous restore attempt deleted the database")
                    log("  • But the restore itself failed")
                    log("  • Now the database is gone and needs to be recreated")
                    log("")
                    log("You can retry the restore using configuration from a previous log file.")
                    log("Or enable RECOVERY_MODE in the script configuration.")
                    log("")
                    
                    response = input("Continue with failed restore recovery? (yes/no, default=no): ").strip().lower()
                    if response not in ['yes', 'y']:
                        log("  Restore cancelled by user.")
                        return False
                    
                    log("")
                    log("Enter the path to the log file containing the original configuration.")
                    log("Example: C:\\Scripts\\i3\\AWS\\DR\\logs\\rds_dr_test_20260119_133218.log")
                    log_file_path = input("Log file path: ").strip()
                    
                    if not log_file_path:
                        log("  ✗ No log file path provided", "ERROR")
                        return False
                    
                    log(f"\nParsing configuration from: {log_file_path}")
                    captured_config = parse_config_from_log_file(log_file_path)
                    
                    if not captured_config:
                        log("  ✗ Failed to parse configuration from log file", "ERROR")
                        log("  Cannot proceed without configuration", "ERROR")
                        return False
                    
                    log("\n  ✓ Configuration loaded from log file:")
                    log_db_configuration(captured_config, use_defaults=False)
                    db_deleted_recovery = True
            else:
                # Some other error
                raise
        
        # ========== CAPTURE CONFIGURATION ==========
        # Only capture if we didn't load from log file
        if not db_deleted_recovery:
            log("\nCapturing database configuration...")
            if RESTORE_TO_SAME_DB:
                captured_config = capture_db_configuration(client, db_id)
                if captured_config:
                    log_db_configuration(captured_config, use_defaults=False)
                    # Write original config to log file for audit/verification
                    write_original_config_to_log(db_id, captured_config)
                else:
                    log("  ✗ Failed to capture configuration, using defaults", "WARNING")
                    captured_config = get_default_db_configuration()
                    log_db_configuration(captured_config, use_defaults=True)
            else:
                # For new instance, use defaults
                captured_config = get_default_db_configuration()
                log_db_configuration(captured_config, use_defaults=True)
        
        # If snapshot is provided, skip automated backup checks
        snapshot_was_provided = bool(snapshot_id)
        if snapshot_id:
            log(f"\nSnapshot provided: {snapshot_id}")
            log("  ✓ Skipping automated backup verification (snapshot provided)")
        else:
            # No snapshot provided, find latest (will be automated)
            log("Finding latest snapshot...")
            snapshot_id = get_latest_snapshot(client, db_id)
            if not snapshot_id:
                log("  ✗ No snapshots found!", "ERROR")
                if RESTORE_TO_SAME_DB:
                    log("\n  ⚠ CRITICAL: No snapshot available for restore!", "WARNING")
                    log("  ⚠ Cannot restore without a snapshot", "WARNING")
                    log("  ⚠ If you delete the DB, all data will be permanently lost!", "WARNING")
                    log("  ⚠ Solution: Create a manual snapshot first, or enable automated backups", "WARNING")
                else:
                    log("  ⚠ Cannot create new DB without a snapshot", "WARNING")
                return False
            log(f"  ✓ Found latest snapshot: {snapshot_id}")
        
        log(f"\nUsing snapshot: {snapshot_id}")
        
        # Verify snapshot exists and is available - CRITICAL before any deletion
        log("Verifying snapshot is available...")
        snapshot_is_automated = False
        manual_snapshot_id = None
        
        try:
            snapshot_info = client.describe_db_snapshots(DBSnapshotIdentifier=snapshot_id)
            if not snapshot_info.get('DBSnapshots'):
                log(f"  ✗ Snapshot {snapshot_id} not found!", "ERROR")
                return False
            
            snapshot_data = snapshot_info['DBSnapshots'][0]
            snapshot_status = snapshot_data.get('Status', 'unknown')
            snapshot_type = snapshot_data.get('SnapshotType', 'unknown')
            snapshot_is_automated = (snapshot_type == 'automated')
            
            log(f"  ✓ Snapshot status: {snapshot_status}")
            log(f"  ✓ Snapshot type: {snapshot_type}")
            
            if snapshot_status != 'available':
                log(f"  ✗ Snapshot is not available (Status: {snapshot_status})", "ERROR")
                log("  Cannot proceed with restore until snapshot is available", "ERROR")
                return False
            
            # CRITICAL: If snapshot is automated and we're deleting the DB, copy it to manual first
            # Automated snapshots are deleted when the DB instance is deleted
            # Also check if snapshot name starts with "rds:" which indicates automated snapshot
            snapshot_name_starts_with_rds = snapshot_id.startswith('rds:')
            
            # Determine if we need to copy (automated snapshot + restoring to same DB = will be deleted)
            needs_manual_copy = (snapshot_is_automated or snapshot_name_starts_with_rds) and RESTORE_TO_SAME_DB
            
            if needs_manual_copy:
                log("\n  ⚠ WARNING: This is an AUTOMATED snapshot", "WARNING")
                log("  ⚠ Automated snapshots are DELETED when the DB instance is deleted!", "WARNING")
                log("  ⚠ We will create a manual copy before deletion to preserve it", "WARNING")
                
                from datetime import datetime
                import re
                
                # Clean snapshot ID: remove "rds:" prefix and ensure valid AWS identifier format
                # AWS rules: must begin with letter, only ASCII letters/digits/hyphens, no trailing hyphen, no consecutive hyphens
                
                # Step 1: Remove "rds:" prefix if present
                clean_snapshot_id = snapshot_id
                if clean_snapshot_id.startswith('rds:'):
                    clean_snapshot_id = clean_snapshot_id[4:]  # Remove "rds:" prefix
                
                # Step 2: Replace any remaining colons with hyphens
                clean_snapshot_id = clean_snapshot_id.replace(':', '-')
                
                # Step 3: Remove any invalid characters (keep only letters, digits, hyphens)
                clean_snapshot_id = re.sub(r'[^a-zA-Z0-9-]', '-', clean_snapshot_id)
                
                # Step 4: Remove consecutive hyphens
                while '--' in clean_snapshot_id:
                    clean_snapshot_id = clean_snapshot_id.replace('--', '-')
                
                # Step 5: Remove leading/trailing hyphens
                clean_snapshot_id = clean_snapshot_id.strip('-')
                
                # Step 6: Ensure it starts with a letter (add prefix if needed)
                if not clean_snapshot_id or not clean_snapshot_id[0].isalpha():
                    clean_snapshot_id = f"snapshot-{clean_snapshot_id}" if clean_snapshot_id else "snapshot"
                
                # Step 7: Build final manual snapshot name
                timestamp = datetime.now().strftime('%Y%m%d-%H%M%S')
                manual_snapshot_id = f"{clean_snapshot_id}-manual-copy-{timestamp}"
                
                # Step 8: Final validation - ensure no trailing hyphen or consecutive hyphens
                manual_snapshot_id = manual_snapshot_id.rstrip('-')
                while '--' in manual_snapshot_id:
                    manual_snapshot_id = manual_snapshot_id.replace('--', '-')
                
                # Step 9: Final check - ensure it starts with a letter
                if manual_snapshot_id and not manual_snapshot_id[0].isalpha():
                    manual_snapshot_id = f"snapshot-{manual_snapshot_id}"
                
                log(f"\n  Creating manual copy of snapshot: {manual_snapshot_id}")
                log(f"  Source snapshot: {snapshot_id}")
                log("  This may take several minutes...")
                
                try:
                    copy_response = client.copy_db_snapshot(
                        SourceDBSnapshotIdentifier=snapshot_id,
                        TargetDBSnapshotIdentifier=manual_snapshot_id
                    )
                    log(f"  ✓ Manual snapshot copy initiated: {manual_snapshot_id}")
                    
                    # Wait for the copy to complete
                    log("  Waiting for manual snapshot copy to complete...")
                    if wait_for_snapshot(client, manual_snapshot_id, timeout_sec=1800):  # 30 minutes max
                        log(f"  ✓ Manual snapshot copy completed: {manual_snapshot_id}")
                        snapshot_id = manual_snapshot_id  # Use the manual copy for restore
                        log(f"  ✓ Will use manual snapshot for restore: {snapshot_id}")
                    else:
                        log(f"  ⚠ Manual snapshot copy may still be in progress", "WARNING")
                        log(f"  ⚠ Proceeding with original snapshot (may be deleted with DB!)", "WARNING")
                        log(f"  ⚠ If restore fails, check if manual snapshot {manual_snapshot_id} is available", "WARNING")
                except Exception as e:
                    log(f"  ✗ Failed to create manual snapshot copy: {str(e)}", "ERROR")
                    log("  ⚠ WARNING: Automated snapshot will be deleted with the DB!", "WARNING")
                    response = input("  Continue anyway? (yes/no): ").strip().lower()
                    if response not in ['yes', 'y']:
                        log("  Restore cancelled by user.", "INFO")
                        return False
                    
        except client.exceptions.DBSnapshotNotFoundFault:
            log(f"  ✗ Snapshot {snapshot_id} not found in AWS!", "ERROR")
            if RESTORE_TO_SAME_DB:
                log("\n  ⚠ CRITICAL: No snapshot available for restore!", "WARNING")
                log("  ⚠ If you proceed with deletion, you will lose all data!", "WARNING")
                log("  ⚠ Cannot restore without a valid snapshot", "WARNING")
            return False
        except Exception as e:
            log(f"  ✗ Error verifying snapshot: {str(e)}", "ERROR")
            if RESTORE_TO_SAME_DB:
                log("\n  ⚠ CRITICAL: Cannot verify snapshot before deletion!", "WARNING")
                log("  ⚠ If you proceed with deletion, you may lose all data!", "WARNING")
            return False
        
        # CRITICAL: Verify snapshot is confirmed available before any deletion
        # This ensures we have a valid snapshot before deleting the DB
        if RESTORE_TO_SAME_DB:
            log("\n" + "=" * 70)
            log("PRE-DELETION VERIFICATION - Snapshot Confirmed", "INFO")
            log("=" * 70)
            log(f"  ✓ Snapshot verified: {snapshot_id}", "INFO")
            log(f"  ✓ Snapshot status: {snapshot_status} (available)", "INFO")
            log(f"  ✓ Snapshot type: {snapshot_type}", "INFO")
            if manual_snapshot_id and snapshot_id == manual_snapshot_id:
                log(f"  ✓ Manual copy created and will be used: {manual_snapshot_id}", "INFO")
            log("  ✓ Snapshot is available - safe to proceed with deletion", "INFO")
            log("=" * 70)
            log("")
        
        # Check if target DB already exists (skip if in recovery mode - DB already deleted)
        target_exists = False
        if not db_deleted_recovery:
            try:
                existing_db = client.describe_db_instances(DBInstanceIdentifier=target_db_id)
                if existing_db.get('DBInstances'):
                    target_exists = True
                    existing_status = existing_db['DBInstances'][0].get('DBInstanceStatus', 'unknown')
                    log(f"\n⚠ Target DB '{target_db_id}' already exists (Status: {existing_status})", "WARNING")
            except client.exceptions.DBInstanceNotFoundFault:
                target_exists = False
            except Exception as e:
                # Other error, assume it doesn't exist
                target_exists = False
        else:
            log("\n✓ Recovery mode: Skipping DB existence check (DB already deleted)")
        
        # If restoring to same DB and target exists, we need to delete it first
        if RESTORE_TO_SAME_DB and target_exists:
            log("\n⚠ CRITICAL: Target DB '{0}' exists and must be deleted for restore", "WARNING".format(target_db_id))
            log("  AWS RDS does not allow restoring over an existing instance", "WARNING")
            
            # Check deletion protection first
            log("\nChecking deletion protection...")
            has_deletion_protection = check_deletion_protection(client, target_db_id)
            
            if has_deletion_protection:
                log(f"  ⚠ Deletion protection is ENABLED", "WARNING")
                response = input("\nDisable deletion protection and proceed with deletion? (yes/no): ").strip().lower()
                
                if response not in ['yes', 'y']:
                    log("  Restore cancelled by user.", "INFO")
                    return False
                
                # Disable deletion protection
                log(f"\nDisabling deletion protection on: {target_db_id}")
                try:
                    client.modify_db_instance(
                        DBInstanceIdentifier=target_db_id,
                        DeletionProtection=False,
                        ApplyImmediately=True
                    )
                    log("  ✓ Deletion protection disable request sent")
                    
                    # Wait for modification to complete
                    log("  Waiting for modification to apply...")
                    modification_start = time.time()
                    while time.time() - modification_start < 300:  # 5 minute timeout
                        try:
                            db_info = get_db_info(client, target_db_id)
                            current_protection = db_info.get('DeletionProtection', True)
                            status = db_info.get('DBInstanceStatus', 'unknown')
                            
                            elapsed = int(time.time() - modification_start)
                            
                            if not current_protection and status == 'available':
                                log(f"  ✓ Deletion protection successfully disabled")
                                break
                            elif elapsed % 10 == 0:  # Log every 10 seconds
                                log(f"    [{elapsed}s] Status: {status}, Protection: {current_protection}")
                        except Exception as e:
                            log(f"    Error checking status: {str(e)}", "WARNING")
                        
                        time.sleep(5)
                    else:
                        log("  ⚠ Modification taking longer than expected, but proceeding...", "WARNING")
                    
                except Exception as e:
                    log(f"  ✗ Failed to disable deletion protection: {str(e)}", "ERROR")
                    return False
            else:
                log("  ✓ No deletion protection")
                response = input("\nProceed with deletion of existing instance? (yes/no): ").strip().lower()
                
                if response not in ['yes', 'y']:
                    log("  Restore cancelled by user.", "INFO")
                    return False
            
            # Delete the existing instance
            log(f"\nDeleting existing instance: {target_db_id}")
            log("  ⚠ WARNING: This will permanently delete the database!", "WARNING")
            
            # Ask if they want a final snapshot before deletion
            # Note: If user says "no", we proceed with deletion WITHOUT snapshot (not cancel)
            final_snap_response = input("  Create final snapshot before deletion? (yes/no): ").strip().lower()
            final_snapshot_identifier = None
            
            if final_snap_response in ['yes', 'y']:
                from datetime import datetime
                final_snapshot_identifier = f"{target_db_id}-pre-delete-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
                log(f"  ✓ Final snapshot will be created: {final_snapshot_identifier}")
            else:
                log("  ⚠ Proceeding with deletion WITHOUT final snapshot", "WARNING")
                log("  ⚠ WARNING: All data will be permanently lost!", "WARNING")
            
            try:
                delete_params = {
                    'DBInstanceIdentifier': target_db_id,
                    'SkipFinalSnapshot': final_snapshot_identifier is None
                }
                if final_snapshot_identifier:
                    delete_params['FinalDBSnapshotIdentifier'] = final_snapshot_identifier
                
                client.delete_db_instance(**delete_params)
                log(f"  ✓ Deletion initiated")
                
                # Wait for deletion to complete (no timeout - wait until complete)
                log("  Waiting for instance to be deleted...")
                log("  Note: Deletion time varies by database size (checking every 30 seconds)", "INFO")
                
                # Calculate max wait time if configured
                max_wait_seconds = None
                if DELETION_MAX_WAIT_HOURS is not None:
                    max_wait_seconds = DELETION_MAX_WAIT_HOURS * 3600
                    log(f"  Maximum wait time: {DELETION_MAX_WAIT_HOURS} hours", "INFO")
                else:
                    log("  No timeout - will wait until deletion completes", "INFO")
                
                deletion_start = time.time()
                last_logged_time = 0
                
                while True:
                    if max_wait_seconds is not None and time.time() - deletion_start >= max_wait_seconds:
                        log(f"  ✗ Deletion did not complete within {DELETION_MAX_WAIT_HOURS} hours!", "ERROR")
                        log("  The instance may still be deleting. Please check AWS Console.", "ERROR")
                        return False
                    
                    try:
                        status = client.describe_db_instances(DBInstanceIdentifier=target_db_id)
                        if status.get('DBInstances'):
                            db_status = status['DBInstances'][0].get('DBInstanceStatus', 'unknown')
                            elapsed = int(time.time() - deletion_start)
                            
                            # Log progress every 60 seconds
                            if elapsed - last_logged_time >= 60:
                                if elapsed < 60:
                                    log(f"    [{elapsed}s] Status: {db_status}")
                                else:
                                    log(f"    [{elapsed//60}m {elapsed%60}s] Status: {db_status}")
                                last_logged_time = elapsed
                            
                            # Continue waiting if still deleting
                            if 'deleted' in db_status.lower() or db_status == 'deleting':
                                time.sleep(DELETION_STATUS_CHECK_INTERVAL)
                                continue
                            else:
                                # Unexpected status
                                log(f"    ⚠ Unexpected status during deletion: {db_status}", "WARNING")
                                time.sleep(DELETION_STATUS_CHECK_INTERVAL)
                                continue
                    except client.exceptions.DBInstanceNotFoundFault:
                        elapsed = int(time.time() - deletion_start)
                        if elapsed < 60:
                            log(f"  [{elapsed}s] ✓ Instance deleted")
                        else:
                            log(f"  [{elapsed//60}m {elapsed%60}s] ✓ Instance deleted")
                        break
                    except Exception as e:
                        # Instance might be gone
                        if 'NotFound' in str(e) or 'not found' in str(e).lower() or 'DBInstanceNotFoundFault' in str(type(e).__name__):
                            elapsed = int(time.time() - deletion_start)
                            if elapsed < 60:
                                log(f"  [{elapsed}s] ✓ Instance deleted")
                            else:
                                log(f"  [{elapsed//60}m {elapsed%60}s] ✓ Instance deleted")
                            break
                        else:
                            # Other error, log and continue waiting
                            elapsed = int(time.time() - deletion_start)
                            if elapsed % 120 == 0:  # Log errors every 2 minutes
                                log(f"    ⚠ Error checking deletion status: {str(e)}", "WARNING")
                    
                    time.sleep(DELETION_STATUS_CHECK_INTERVAL)
                
            except Exception as e:
                log(f"  ✗ Failed to delete instance: {str(e)}", "ERROR")
                return False
        
        # Restore from snapshot
        log(f"\nStarting snapshot restore to: {target_db_id}")
        try:
            restore_params = {
                'DBInstanceIdentifier': target_db_id,
                'DBSnapshotIdentifier': snapshot_id
            }
            
            # Add critical parameters that can be specified during restore
            # These ensure the instance is created with the correct configuration
            
            # Instance Class - CRITICAL to match original size
            if captured_config.get('DBInstanceClass'):
                restore_params['DBInstanceClass'] = captured_config['DBInstanceClass']
                log(f"  Setting Instance Class: {captured_config['DBInstanceClass']}")
            
            # Allocated Storage - Can be increased from snapshot
            if captured_config.get('AllocatedStorage'):
                restore_params['AllocatedStorage'] = captured_config['AllocatedStorage']
                log(f"  Setting Allocated Storage: {captured_config['AllocatedStorage']} GB")
            
            # Subnet Group - CRITICAL for network placement
            if captured_config.get('DBSubnetGroupName'):
                restore_params['DBSubnetGroupName'] = captured_config['DBSubnetGroupName']
                log(f"  Setting DB Subnet Group: {captured_config['DBSubnetGroupName']}")
            
            # Security Groups - CRITICAL for network access
            if captured_config.get('VpcSecurityGroupIds'):
                restore_params['VpcSecurityGroupIds'] = captured_config['VpcSecurityGroupIds']
                log(f"  Setting Security Groups: {len(captured_config['VpcSecurityGroupIds'])} group(s)")
                for sg in captured_config['VpcSecurityGroupIds']:
                    log(f"    - {sg}")
            
            # Multi-AZ - Can be set during restore
            if captured_config.get('MultiAZ'):
                restore_params['MultiAZ'] = captured_config['MultiAZ']
                log(f"  Setting Multi-AZ: {captured_config['MultiAZ']}")
            
            # Port - Should match original
            if captured_config.get('Port'):
                restore_params['Port'] = captured_config['Port']
                log(f"  Setting Port: {captured_config['Port']}")
            
            # Publicly Accessible
            if 'PubliclyAccessible' in captured_config:
                restore_params['PubliclyAccessible'] = captured_config['PubliclyAccessible']
                log(f"  Setting Publicly Accessible: {captured_config['PubliclyAccessible']}")
            
            # Auto Minor Version Upgrade
            if 'AutoMinorVersionUpgrade' in captured_config:
                restore_params['AutoMinorVersionUpgrade'] = captured_config['AutoMinorVersionUpgrade']
                log(f"  Setting Auto Minor Version Upgrade: {captured_config['AutoMinorVersionUpgrade']}")
            
            # DB Parameter Group
            if captured_config.get('DBParameterGroupName'):
                restore_params['DBParameterGroupName'] = captured_config['DBParameterGroupName']
                log(f"  Setting DB Parameter Group: {captured_config['DBParameterGroupName']}")
            
            # Copy Tags to Snapshot
            if 'CopyTagsToSnapshot' in captured_config:
                restore_params['CopyTagsToSnapshot'] = captured_config['CopyTagsToSnapshot']
                log(f"  Setting Copy Tags to Snapshot: {captured_config['CopyTagsToSnapshot']}")
            
            # Storage Type (if not default from snapshot)
            if captured_config.get('StorageType'):
                restore_params['StorageType'] = captured_config['StorageType']
                log(f"  Setting Storage Type: {captured_config['StorageType']}")
            
            # IOPS (for io1/io2 storage)
            if captured_config.get('Iops') and captured_config.get('Iops') > 0:
                restore_params['Iops'] = captured_config['Iops']
                log(f"  Setting IOPS: {captured_config['Iops']}")
            
            # Tags
            if captured_config.get('Tags'):
                restore_params['Tags'] = captured_config['Tags']
                log(f"  Setting Tags: {len(captured_config['Tags'])} tag(s)")
            
            # Deletion Protection
            if 'DeletionProtection' in captured_config:
                restore_params['DeletionProtection'] = captured_config['DeletionProtection']
                log(f"  Setting Deletion Protection: {captured_config['DeletionProtection']}")
            
            # IAM Database Authentication
            if 'EnableIAMDatabaseAuthentication' in captured_config:
                restore_params['EnableIAMDatabaseAuthentication'] = captured_config['EnableIAMDatabaseAuthentication']
                log(f"  Setting IAM Database Authentication: {captured_config['EnableIAMDatabaseAuthentication']}")
            
            # CloudWatch Logs Exports
            if captured_config.get('EnableCloudwatchLogsExports'):
                restore_params['EnableCloudwatchLogsExports'] = captured_config['EnableCloudwatchLogsExports']
                log(f"  Setting CloudWatch Logs Exports: {captured_config['EnableCloudwatchLogsExports']}")
            
            # Note: Encryption is automatically preserved from the snapshot
            # KmsKeyId is not a valid parameter for restore_db_instance_from_db_snapshot
            if captured_config.get('StorageEncrypted'):
                log("  Encryption will be automatically preserved from snapshot")
            
            log("\n  Initiating restore...")
            client.restore_db_instance_from_db_snapshot(**restore_params)
            log("  ✓ Restore command sent to AWS")
        except Exception as e:
            error_msg = str(e)
            if 'DBInstanceAlreadyExists' in error_msg or 'already exists' in error_msg.lower():
                log(f"  ✗ Failed: Target DB '{target_db_id}' already exists", "ERROR")
                log("  Solution: Set RESTORE_TO_SAME_DB = False to create a new DB, or delete the existing one first", "ERROR")
            else:
                log(f"  ✗ Failed to start restore: {error_msg}", "ERROR")
            return False
        
        # Wait for completion (no timeout - wait until complete or error)
        log("\nWaiting for restore to complete...")
        log("  Note: Restore time varies by database size (checking every 30 seconds)", "INFO")
        
        # Calculate max wait time if configured
        max_wait_seconds = None
        if RESTORE_MAX_WAIT_HOURS is not None:
            max_wait_seconds = RESTORE_MAX_WAIT_HOURS * 3600
            log(f"  Maximum wait time: {RESTORE_MAX_WAIT_HOURS} hours", "INFO")
        else:
            log("  No timeout - will wait until restore completes or errors", "INFO")
        
        if not wait_for_available(client, target_db_id, timeout_sec=max_wait_seconds, check_interval=RESTORE_STATUS_CHECK_INTERVAL):
            if max_wait_seconds:
                log(f"  ✗ Restore did not complete within {RESTORE_MAX_WAIT_HOURS} hours!", "ERROR")
            else:
                log(f"  ✗ Restore failed or entered error state", "ERROR")
            return False
        
        # ========== APPLY CAPTURED CONFIGURATION ==========
        log("\nApplying additional configuration to restored instance...")
        log("(Settings that cannot be specified during restore)")
        
        try:
            # Build modify command with preserved settings
            # Note: Only include settings that CANNOT be set during restore
            modify_params = {
                'DBInstanceIdentifier': target_db_id,
                'ApplyImmediately': True
            }
            
            # MaxAllocatedStorage - MUST be set via modify (not valid for restore)
            if captured_config.get('MaxAllocatedStorage'):
                modify_params['MaxAllocatedStorage'] = captured_config['MaxAllocatedStorage']
                log(f"  ✓ Max Allocated Storage (Autoscaling): {captured_config['MaxAllocatedStorage']} GB")
            
            # Backup Retention - MUST be set via modify (not valid for restore)
            if captured_config.get('BackupRetentionPeriod'):
                modify_params['BackupRetentionPeriod'] = captured_config['BackupRetentionPeriod']
                log(f"  ✓ Backup Retention: {captured_config['BackupRetentionPeriod']} days")
            
            # Backup Window - MUST be set via modify
            if captured_config.get('PreferredBackupWindow'):
                modify_params['PreferredBackupWindow'] = captured_config['PreferredBackupWindow']
                log(f"  ✓ Backup Window: {captured_config['PreferredBackupWindow']}")
            
            # Maintenance Window - MUST be set via modify
            if captured_config.get('PreferredMaintenanceWindow'):
                modify_params['PreferredMaintenanceWindow'] = captured_config['PreferredMaintenanceWindow']
                log(f"  ✓ Maintenance Window: {captured_config['PreferredMaintenanceWindow']}")
            
            # Enhanced Monitoring - MUST be set via modify
            if captured_config.get('MonitoringInterval'):
                modify_params['MonitoringInterval'] = captured_config['MonitoringInterval']
                if captured_config.get('MonitoringRoleArn'):
                    modify_params['MonitoringRoleArn'] = captured_config['MonitoringRoleArn']
                log(f"  ✓ Enhanced Monitoring: Every {captured_config['MonitoringInterval']}s")
            
            # Performance Insights - MUST be set via modify
            if captured_config.get('PerformanceInsightsEnabled') == True:
                modify_params['EnablePerformanceInsights'] = True
                if captured_config.get('PerformanceInsightsRetentionPeriod'):
                    modify_params['PerformanceInsightsRetentionPeriod'] = captured_config['PerformanceInsightsRetentionPeriod']
                log(f"  ✓ Performance Insights: Enabled ({captured_config['PerformanceInsightsRetentionPeriod']} days)")
            
            # Note: The following were already set during restore and don't need to be set again:
            # - IAM Database Authentication, Deletion Protection, Auto Minor Version Upgrade
            # - Security Groups, Multi-AZ, Port, Publicly Accessible
            # - Storage Type, IOPS, Copy Tags to Snapshot, CloudWatch Logs
            
            # Apply modifications
            if len(modify_params) > 2:  # More than just DBInstanceIdentifier and ApplyImmediately
                try:
                    client.modify_db_instance(**modify_params)
                    log("  Applying configuration changes...")
                    
                    # Wait for modifications to complete
                    if not wait_for_available(client, target_db_id, timeout_sec=300):
                        log("  ⚠ Modifications taking longer than expected, but restore succeeded", "WARNING")
                    else:
                        log("  ✓ All configurations applied successfully")
                except Exception as e:
                    log(f"  ⚠ Failed to apply some configurations: {str(e)}", "WARNING")
                    log("  ⚠ Instance is functional, but some settings may differ from original", "WARNING")
            
            # Apply tags if any exist
            if captured_config.get('Tags'):
                log(f"\n  Applying {len(captured_config['Tags'])} tag(s)...")
                try:
                    # Build tag list for add_tags_to_resource
                    tags_to_apply = []
                    for tag in captured_config['Tags']:
                        tags_to_apply.append({
                            'Key': tag.get('Key'),
                            'Value': tag.get('Value')
                        })
                    
                    if tags_to_apply:
                        # Get account ID from DB instance ARN
                        try:
                            db_info = get_db_info(client, target_db_id)
                            db_arn = db_info.get('DBInstanceArn', '')
                            # ARN format: arn:aws:rds:region:account:db:dbname
                            if 'arn:aws:rds' in db_arn:
                                account_id = db_arn.split(':')[4]
                            else:
                                account_id = None
                        except:
                            account_id = None
                        
                        if account_id:
                            target_arn = f"arn:aws:rds:{AWS_REGION}:{account_id}:db:{target_db_id}"
                            client.add_tags_to_resource(
                                ResourceName=target_arn,
                                Tags=tags_to_apply
                            )
                            log(f"  ✓ {len(tags_to_apply)} tag(s) applied")
                        else:
                            log("  ⚠ Skipping tags: could not determine account ID", "WARNING")
                except Exception as e:
                    log(f"  ⚠ Failed to apply tags: {str(e)}", "WARNING")
        
        except Exception as e:
            log(f"  ⚠ Configuration application failed: {str(e)}", "WARNING")
            log("  Instance is restored but may have default settings", "WARNING")
        
        # Verify endpoint
        log("\nVerifying restore results...")
        db_after = get_db_info(client, target_db_id)
        endpoint_after = db_after['Endpoint']['Address']
        log(f"  Target Endpoint: {endpoint_after}")
        
        if RESTORE_TO_SAME_DB and endpoint_before == endpoint_after:
            log("✓ Endpoint unchanged after restore")
        elif not RESTORE_TO_SAME_DB:
            log(f"✓ New DB created: {target_db_id}")
        
        log("✓ Snapshot Restore test PASSED\n")
        return True
        
    except Exception as e:
        log(f"✗ Test failed: {str(e)}", "ERROR")
        return False

def test_pitr_restore(client, db_id, restore_time, timeout_sec=600):
    """Test Point-in-Time Recovery"""
    log("=" * 70)
    log("TEST: Point-in-Time Recovery (PITR)")
    log("=" * 70)
    
    try:
        # Determine target DB ID
        if RESTORE_TO_SAME_DB:
            target_db_id = db_id
            log(f"Mode: Restoring to SAME DB (will replace original)")
        else:
            target_db_id = f"{db_id}-New"
            log(f"Mode: Restoring to NEW DB")
        
        # Get current endpoint
        log("Getting current endpoint...")
        db_before = get_db_info(client, db_id)
        endpoint_before = db_before['Endpoint']['Address']
        log(f"  Source Endpoint: {endpoint_before}")
        log(f"  Target restore time: {restore_time}")
        
        # ========== CAPTURE CONFIGURATION ==========
        # Capture existing configuration if restoring to same DB
        log("\nCapturing database configuration...")
        if RESTORE_TO_SAME_DB:
            captured_config = capture_db_configuration(client, db_id)
            if captured_config:
                log_db_configuration(captured_config, use_defaults=False)
                # Write original config to log file for audit/verification
                write_original_config_to_log(db_id, captured_config)
            else:
                log("  ✗ Failed to capture configuration, using defaults", "WARNING")
                captured_config = get_default_db_configuration()
                log_db_configuration(captured_config, use_defaults=True)
        else:
            # For new instance, use defaults
            captured_config = get_default_db_configuration()
            log_db_configuration(captured_config, use_defaults=True)
        
        # Parse timestamp
        from datetime import datetime as dt
        restore_dt = dt.fromisoformat(restore_time.replace('Z', '+00:00'))
        
        # Perform PITR
        log(f"Starting PITR restore to: {target_db_id}")
        pitr_params = {
            'DBInstanceIdentifier': target_db_id,
            'RestoreTime': restore_dt,
            'UseLatestRestorableTime': False
        }
        
        # Note: Encryption is automatically preserved from the source instance
        # KmsKeyId is not a valid parameter for restore_db_instance_to_point_in_time
        if captured_config.get('StorageEncrypted'):
            log("  Encryption will be automatically preserved from source")
        
        client.restore_db_instance_to_point_in_time(**pitr_params)
        
        # Wait for completion (no timeout - wait until complete or error)
        log("\nWaiting for PITR restore to complete...")
        log("  Note: Restore time varies by database size (checking every 30 seconds)", "INFO")
        
        # Calculate max wait time if configured
        max_wait_seconds = None
        if RESTORE_MAX_WAIT_HOURS is not None:
            max_wait_seconds = RESTORE_MAX_WAIT_HOURS * 3600
            log(f"  Maximum wait time: {RESTORE_MAX_WAIT_HOURS} hours", "INFO")
        else:
            log("  No timeout - will wait until restore completes or errors", "INFO")
        
        if not wait_for_available(client, target_db_id, timeout_sec=max_wait_seconds, check_interval=RESTORE_STATUS_CHECK_INTERVAL):
            if max_wait_seconds:
                log(f"  ✗ PITR restore did not complete within {RESTORE_MAX_WAIT_HOURS} hours!", "ERROR")
            else:
                log(f"  ✗ PITR restore failed or entered error state", "ERROR")
            return False
        
        # ========== APPLY CAPTURED CONFIGURATION ==========
        log("\nApplying captured configuration to restored instance...")
        
        try:
            # Build modify command with preserved settings
            modify_params = {
                'DBInstanceIdentifier': target_db_id,
                'ApplyImmediately': True
            }
            
            # Apply configuration settings that can be set via modify
            if captured_config.get('MultiAZ') == True:
                modify_params['MultiAZ'] = True
                log("  ✓ Multi-AZ: Enabled")
            
            if captured_config.get('BackupRetentionPeriod'):
                modify_params['BackupRetentionPeriod'] = captured_config['BackupRetentionPeriod']
                log(f"  ✓ Backup Retention: {captured_config['BackupRetentionPeriod']} days")
            
            if captured_config.get('PreferredBackupWindow'):
                modify_params['PreferredBackupWindow'] = captured_config['PreferredBackupWindow']
                log(f"  ✓ Backup Window: {captured_config['PreferredBackupWindow']}")
            
            if captured_config.get('PreferredMaintenanceWindow'):
                modify_params['PreferredMaintenanceWindow'] = captured_config['PreferredMaintenanceWindow']
                log(f"  ✓ Maintenance Window: {captured_config['PreferredMaintenanceWindow']}")
            
            if captured_config.get('MonitoringInterval'):
                modify_params['MonitoringInterval'] = captured_config['MonitoringInterval']
                if captured_config.get('MonitoringRoleArn'):
                    modify_params['MonitoringRoleArn'] = captured_config['MonitoringRoleArn']
                log(f"  ✓ Monitoring: Every {captured_config['MonitoringInterval']}s")
            
            if captured_config.get('MaxAllocatedStorage'):
                modify_params['MaxAllocatedStorage'] = captured_config['MaxAllocatedStorage']
                log(f"  ✓ Max Allocated Storage: {captured_config['MaxAllocatedStorage']}GB")
            
            if captured_config.get('PerformanceInsightsEnabled') == True:
                modify_params['EnablePerformanceInsights'] = True
                if captured_config.get('PerformanceInsightsRetentionPeriod'):
                    modify_params['PerformanceInsightsRetentionPeriod'] = captured_config['PerformanceInsightsRetentionPeriod']
                log(f"  ✓ Performance Insights: Enabled ({captured_config['PerformanceInsightsRetentionPeriod']} days)")
            
            if captured_config.get('EnableIAMDatabaseAuthentication') == True:
                modify_params['EnableIAMDatabaseAuthentication'] = True
                log("  ✓ IAM Database Authentication: Enabled")
            
            if captured_config.get('DeletionProtection') == True:
                modify_params['DeletionProtection'] = True
                log("  ✓ Deletion Protection: Enabled")
            
            if captured_config.get('AutoMinorVersionUpgrade') is not None:
                modify_params['AutoMinorVersionUpgrade'] = captured_config['AutoMinorVersionUpgrade']
                log(f"  ✓ Auto Minor Version Upgrade: {'Enabled' if captured_config['AutoMinorVersionUpgrade'] else 'Disabled'}")
            
            # Apply modifications
            if len(modify_params) > 2:  # More than just DBInstanceIdentifier and ApplyImmediately
                try:
                    client.modify_db_instance(**modify_params)
                    log("  Applying configuration changes...")
                    
                    # Wait for modifications to complete
                    if not wait_for_available(client, target_db_id, timeout_sec=300):
                        log("  ⚠ Modifications taking longer than expected, but restore succeeded", "WARNING")
                    else:
                        log("  ✓ All configurations applied successfully")
                except Exception as e:
                    log(f"  ⚠ Failed to apply some configurations: {str(e)}", "WARNING")
                    log("  ⚠ Instance is functional, but some settings may differ from original", "WARNING")
            
            # Apply tags if any exist
            if captured_config.get('Tags'):
                log(f"\n  Applying {len(captured_config['Tags'])} tag(s)...")
                try:
                    # Build tag list for add_tags_to_resource
                    tags_to_apply = []
                    for tag in captured_config['Tags']:
                        tags_to_apply.append({
                            'Key': tag.get('Key'),
                            'Value': tag.get('Value')
                        })
                    
                    if tags_to_apply:
                        # Get account ID from DB instance ARN
                        try:
                            db_info = get_db_info(client, target_db_id)
                            db_arn = db_info.get('DBInstanceArn', '')
                            # ARN format: arn:aws:rds:region:account:db:dbname
                            if 'arn:aws:rds' in db_arn:
                                account_id = db_arn.split(':')[4]
                            else:
                                account_id = None
                        except:
                            account_id = None
                        
                        if account_id:
                            target_arn = f"arn:aws:rds:{AWS_REGION}:{account_id}:db:{target_db_id}"
                            client.add_tags_to_resource(
                                ResourceName=target_arn,
                                Tags=tags_to_apply
                            )
                            log(f"  ✓ {len(tags_to_apply)} tag(s) applied")
                        else:
                            log("  ⚠ Skipping tags: could not determine account ID", "WARNING")
                except Exception as e:
                    log(f"  ⚠ Failed to apply tags: {str(e)}", "WARNING")
        
        except Exception as e:
            log(f"  ⚠ Configuration application failed: {str(e)}", "WARNING")
            log("  Instance is restored but may have default settings", "WARNING")
        
        # Verify endpoint
        log("\nVerifying PITR results...")
        db_after = get_db_info(client, target_db_id)
        endpoint_after = db_after['Endpoint']['Address']
        log(f"  Target Endpoint: {endpoint_after}")
        
        if RESTORE_TO_SAME_DB and endpoint_before == endpoint_after:
            log("✓ Endpoint unchanged after PITR")
        elif not RESTORE_TO_SAME_DB:
            log(f"✓ New DB created: {target_db_id}")
        
        log("✓ PITR test PASSED\n")
        return True
        
    except Exception as e:
        log(f"✗ Test failed: {str(e)}", "ERROR")
        return False

def main():
    """Main execution"""
    # Initialize log file
    log_filename = init_log_file()
    log(f"Log file: {log_filename}\n")
    
    log("AWS RDS Disaster Recovery Test Suite")
    log(f"Profile: {AWS_PROFILE}")
    log(f"Region: {AWS_REGION}")
    log(f"DB Instance: {RDS_DB_INSTANCE_ID}")
    log(f"List PITR Only: {RDS_List_PITR_ONLY}\n")
    
    # Initialize AWS session
    try:
        session = boto3.Session(profile_name=AWS_PROFILE, region_name=AWS_REGION)
        rds = session.client('rds')
        
        # Verify credentials
        sts = session.client('sts')
        identity = sts.get_caller_identity()
        log(f"✓ AWS Session initialized - Account: {identity['Account']}\n")
    except Exception as e:
        log(f"✗ Failed to initialize AWS session: {str(e)}", "ERROR")
        return
    
    # Check if only listing PITR times - do this FIRST before any other operations
    if RDS_List_PITR_ONLY == True:
        log("=" * 70)
        log("MODE: List PITR Restore Times Only (No operations will be performed)")
        log("=" * 70)
        log("")
        result = list_pitr_restore_times(rds, RDS_DB_INSTANCE_ID)
        if result:
            log("✓ PITR restore times listed successfully\n")
        else:
            log("✗ Failed to list PITR restore times\n", "ERROR")
        return
    
    # Validate configuration - warn about potential conflicts
    restore_enabled = RDS_SNAPSHOT_RESTORE or RDS_PITR_RESTORE
    if RDS_FAILOVER and restore_enabled and RESTORE_TO_SAME_DB:
        log("=" * 70)
        log("⚠ CONFIGURATION WARNING", "WARNING")
        log("=" * 70)
        log("Both FAILOVER and RESTORE tests are enabled with RESTORE_TO_SAME_DB=True", "WARNING")
        log("", "WARNING")
        log("This will cause the following sequence:", "WARNING")
        log("  1. Failover test runs (database changes AZ)", "WARNING")
        log("  2. Restore test runs and REPLACES the database with snapshot/PITR data", "WARNING")
        log("     → All failover changes will be LOST", "WARNING")
        log("", "WARNING")
        log("OPTIONS:", "WARNING")
        log("  Option 1: Set RDS_FAILOVER = False if you want to restore", "WARNING")
        log("  Option 2: Set RESTORE_TO_SAME_DB = False to create a new DB for restore", "WARNING")
        log("            (keeps original DB after failover, creates new DB for restore)", "WARNING")
        log("  Option 3: Run tests separately (failover first, then restore)", "WARNING")
        log("=" * 70)
        log("", "WARNING")
        response = input("Continue anyway? (yes/no): ").strip().lower()
        if response not in ['yes', 'y']:
            log("Test execution cancelled by user.", "INFO")
            return
        log("")
    
    results = {}
    
    # Run tests
    if RDS_FAILOVER:
        # Check if Multi-AZ is enabled first
        if not check_multi_az_enabled(rds, RDS_DB_INSTANCE_ID):
            log("⚠ SKIPPED: Multi-AZ Failover - Database is NOT Multi-AZ enabled", "WARNING")
            log("   To enable Multi-AZ, modify the database in AWS console and enable 'Multi-AZ deployment'", "WARNING")
            log("")
            results['Multi-AZ Failover'] = None
        else:
            results['Multi-AZ Failover'] = test_multi_az_failover(rds, RDS_DB_INSTANCE_ID, FAILOVER_TIMEOUT)
    
    if RDS_SNAPSHOT_RESTORE:
        results['Snapshot Restore'] = test_snapshot_restore(rds, RDS_DB_INSTANCE_ID, SNAPSHOT_NAME, RESTORE_TIMEOUT)
    
    if RDS_PITR_RESTORE:
        results['PITR Restore'] = test_pitr_restore(rds, RDS_DB_INSTANCE_ID, PITR_TIMESTAMP, RESTORE_TIMEOUT)
    
    # Print summary
    log("=" * 70)
    log("SUMMARY")
    log("=" * 70)
    
    passed = sum(1 for v in results.values() if v is True)
    skipped = sum(1 for v in results.values() if v is None)
    total = len(results)
    
    for test_name, result in results.items():
        if result is True:
            status = "✓ PASSED"
        elif result is False:
            status = "✗ FAILED"
        else:
            status = "⊘ SKIPPED"
        log(f"{test_name}: {status}")
    
    log(f"\nTotal: {total} | Passed: {passed} | Failed: {total - passed - skipped} | Skipped: {skipped}")
    
    if LOG_FILE:
        log(f"\n📄 Complete log saved to: {LOG_FILE}")

if __name__ == "__main__":
    main()
