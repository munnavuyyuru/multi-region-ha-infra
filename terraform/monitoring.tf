# Core CloudWatch alarms for the HA lab.
#
# Alarms publish to a regional SNS topic. Set alarm_email to subscribe an
# address (AWS sends a confirmation email that must be accepted). These alarms
# are basic operational coverage, not a full production observability stack.

locals {
  primary_alert_topic_name = "ha-primary-alerts"
  dr_alert_topic_name      = "ha-dr-alerts"
}

resource "aws_sns_topic" "primary_alerts" {
  name = local.primary_alert_topic_name
}

resource "aws_sns_topic_policy" "primary_alerts" {
  arn = aws_sns_topic.primary_alerts.arn

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "AllowAccountOwner"
        Effect = "Allow"
        Principal = {
          AWS = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:root"
        }
        Action = [
          "sns:GetTopicAttributes",
          "sns:SetTopicAttributes",
          "sns:AddPermission",
          "sns:RemovePermission",
          "sns:DeleteTopic",
          "sns:Subscribe",
          "sns:ListSubscriptionsByTopic",
          "sns:Publish"
        ]
        Resource = aws_sns_topic.primary_alerts.arn
      },
      {
        Sid       = "AllowCloudWatchPublish"
        Effect    = "Allow"
        Principal = { Service = "cloudwatch.amazonaws.com" }
        Action    = "sns:Publish"
        Resource  = aws_sns_topic.primary_alerts.arn
      }
    ]
  })
}

resource "aws_sns_topic" "dr_alerts" {
  provider = aws.dr
  name     = local.dr_alert_topic_name
}

resource "aws_sns_topic_policy" "dr_alerts" {
  provider = aws.dr
  arn      = aws_sns_topic.dr_alerts.arn

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "AllowAccountOwner"
        Effect = "Allow"
        Principal = {
          AWS = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:root"
        }
        Action = [
          "sns:GetTopicAttributes",
          "sns:SetTopicAttributes",
          "sns:AddPermission",
          "sns:RemovePermission",
          "sns:DeleteTopic",
          "sns:Subscribe",
          "sns:ListSubscriptionsByTopic",
          "sns:Publish"
        ]
        Resource = aws_sns_topic.dr_alerts.arn
      },
      {
        Sid       = "AllowCloudWatchPublish"
        Effect    = "Allow"
        Principal = { Service = "cloudwatch.amazonaws.com" }
        Action    = "sns:Publish"
        Resource  = aws_sns_topic.dr_alerts.arn
      }
    ]
  })
}

resource "aws_sns_topic_subscription" "primary_email" {
  count     = var.alarm_email != "" ? 1 : 0
  topic_arn = aws_sns_topic.primary_alerts.arn
  protocol  = "email"
  endpoint  = var.alarm_email
}

resource "aws_sns_topic_subscription" "dr_email" {
  provider  = aws.dr
  count     = var.alarm_email != "" ? 1 : 0
  topic_arn = aws_sns_topic.dr_alerts.arn
  protocol  = "email"
  endpoint  = var.alarm_email
}

resource "aws_cloudwatch_metric_alarm" "primary_db_cpu_high" {
  alarm_name          = "ha-primary-db-cpu-high"
  alarm_description   = "Mumbai primary RDS CPU utilization is above 80% for 15 minutes."
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 3
  metric_name         = "CPUUtilization"
  namespace           = "AWS/RDS"
  period              = 300
  statistic           = "Average"
  threshold           = 80
  treat_missing_data  = "notBreaching"
  dimensions = {
    DBInstanceIdentifier = aws_db_instance.primary.identifier
  }
  alarm_actions = [aws_sns_topic.primary_alerts.arn]
  ok_actions    = [aws_sns_topic.primary_alerts.arn]

  tags = {
    Name = "ha-primary-db-cpu-high"
    Role = "primary"
  }
}

resource "aws_cloudwatch_metric_alarm" "primary_alb_5xx" {
  alarm_name          = "ha-primary-alb-5xx-high"
  alarm_description   = "Mumbai ALB returned more than 5 itself-generated 5xx responses in 5 minutes."
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 1
  metric_name         = "HTTPCode_ELB_5XX_Count"
  namespace           = "AWS/ApplicationELB"
  period              = 300
  statistic           = "Sum"
  threshold           = 5
  treat_missing_data  = "notBreaching"
  dimensions = {
    LoadBalancer = module.primary_application.alb_arn_suffix
  }
  alarm_actions = [aws_sns_topic.primary_alerts.arn]
  ok_actions    = [aws_sns_topic.primary_alerts.arn]

  tags = {
    Name = "ha-primary-alb-5xx-high"
    Role = "primary"
  }
}

# ReplicaLag stops being emitted after the DR database is promoted and no longer
# a replica; treating missing data as notBreaching avoids a permanent false alarm.
resource "aws_cloudwatch_metric_alarm" "dr_db_replica_lag" {
  provider            = aws.dr
  alarm_name          = "ha-dr-db-replica-lag-high"
  alarm_description   = "Singapore DR replica lag is above 300 seconds for 10 minutes."
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 2
  metric_name         = "ReplicaLag"
  namespace           = "AWS/RDS"
  period              = 300
  statistic           = "Average"
  threshold           = 300
  treat_missing_data  = "notBreaching"
  dimensions = {
    DBInstanceIdentifier = aws_db_instance.dr_replica.identifier
  }
  alarm_actions = [aws_sns_topic.dr_alerts.arn]
  ok_actions    = [aws_sns_topic.dr_alerts.arn]

  tags = {
    Name = "ha-dr-db-replica-lag-high"
    Role = "replica"
  }
}

resource "aws_cloudwatch_metric_alarm" "dr_alb_5xx" {
  provider            = aws.dr
  alarm_name          = "ha-dr-alb-5xx-high"
  alarm_description   = "Singapore ALB returned more than 5 itself-generated 5xx responses in 5 minutes."
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 1
  metric_name         = "HTTPCode_ELB_5XX_Count"
  namespace           = "AWS/ApplicationELB"
  period              = 300
  statistic           = "Sum"
  threshold           = 5
  treat_missing_data  = "notBreaching"
  dimensions = {
    LoadBalancer = module.dr_application.alb_arn_suffix
  }
  alarm_actions = [aws_sns_topic.dr_alerts.arn]
  ok_actions    = [aws_sns_topic.dr_alerts.arn]

  tags = {
    Name = "ha-dr-alb-5xx-high"
    Role = "dr"
  }
}

output "primary_alert_topic_arn" {
  description = "SNS topic ARN for Mumbai primary alarms"
  value       = aws_sns_topic.primary_alerts.arn
}

output "dr_alert_topic_arn" {
  description = "SNS topic ARN for Singapore DR alarms"
  value       = aws_sns_topic.dr_alerts.arn
}
