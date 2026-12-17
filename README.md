# MUDASSIR ARSALAN – LIVE SERVER MONITORING DASHBOARD

A responsive EC2 monitoring dashboard for Amazon Linux 2023. Host metrics are read from `psutil`; AWS metrics and alarms are fetched using the instance's IAM role via boto3. The browser polls the Flask API every 2 seconds.

## Metrics and limitations
- CPU, RAM, root filesystem, network byte counters/rates, hostname, platform and boot uptime: live host values from `psutil`/Linux.
- Response time: measured browser-to-dashboard API round-trip time.
- Uptime percentage: shown as N/A because a trustworthy availability percentage requires persistent historical monitoring; this project displays the actual time since the last host boot instead of inventing an SLA percentage.
- CloudWatch: AWS/EC2 CPUUtilization, NetworkIn, NetworkOut, StatusCheckFailed and CloudWatch alarms. CloudWatch standard EC2 metrics are typically published at 5-minute granularity unless detailed monitoring is enabled, so those values may be older than the 2-second host telemetry.
- No fabricated metric history is seeded. Charts begin empty and fill with observed samples.

## EC2 deployment (Amazon Linux 2023)

Upload/extract the project on the EC2 instance, then:

```bash
cd mudassir-ec2-live-monitor
chmod +x install.sh
sudo bash install.sh
```

The installer asks for a dashboard password, AWS region, instance ID and maximum CPU test duration. It installs Python packages, creates a dedicated Linux service account, writes protected environment configuration, configures Gunicorn + Nginx, and enables systemd services.

Open `http://EC2_PUBLIC_IP/`. In the EC2 security group allow inbound TCP/80 only from your own public IP (do not expose port 5000). For production internet access, put HTTPS in front of Nginx (for example, an ALB with ACM TLS) and set `COOKIE_SECURE=1` in `/etc/mudassir-ec2-monitor/environment`, then restart the service.

## IAM role for CloudWatch

Attach an EC2 instance profile role with this least-privilege read-only policy. Replace the region and account/instance scope as appropriate; the `DescribeAlarms` action does not support resource-level restrictions, so it uses `"*"`.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ReadEC2CloudWatchMetrics",
      "Effect": "Allow",
      "Action": ["cloudwatch:GetMetricData"],
      "Resource": "*"
    },
    {
      "Sid": "ReadCloudWatchAlarms",
      "Effect": "Allow",
      "Action": ["cloudwatch:DescribeAlarms"],
      "Resource": "*"
    }
  ]
}
```

No AWS access keys are stored. boto3 automatically uses the EC2 instance profile credentials. Confirm the role is attached and the instance metadata service is reachable. `EC2_INSTANCE_ID` and `AWS_REGION` are configured by the installer.

## CPU load test safety
The test uses one worker thread with a 35% duty-cycle cap and automatically ends after the selected 15/30/60 seconds. The installer enforces a maximum duration of 60 seconds. Stop is available at any time. This is a bounded demonstration load generator, not a benchmark.

## Operations

```bash
sudo systemctl status mudassir-monitor
sudo journalctl -u mudassir-monitor -f
sudo systemctl restart mudassir-monitor
sudo systemctl status nginx
sudo nginx -t
```

To change the dashboard password, edit `DASHBOARD_PASSWORD` in `/etc/mudassir-ec2-monitor/environment` as root and restart the service. Keep this file root-readable only.

## Files

- `app.py` – Flask routes, psutil collection, CloudWatch calls, bounded CPU test
- `requirements.txt` – Python dependencies
- `templates/index.html` – dashboard and login views
- `static/style.css` – responsive dark glass/neon theme
- `static/script.js` – 2-second fetch polling and Chart.js graphs
- `install.sh` – Amazon Linux 2023 installer and systemd/Nginx setup
