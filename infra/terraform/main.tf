terraform {
  required_version = ">= 1.5"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.0"
    }
  }
}

provider "aws" {
  region = var.aws_region
}

variable "aws_region" {
  type    = string
  default = "ap-southeast-2"
}

variable "project_name" {
  type    = string
  default = "nsw-cam-archive"
}

variable "portal_admin_password" {
  type      = string
  default   = "NswAdmin!2027"
  sensitive = true
}

variable "portal_domain" {
  type        = string
  default     = ""
  description = "Optional custom domain (leave empty to use free automatic <ip>.sslip.io HTTPS)"
}

resource "aws_s3_bucket" "archive" {
  bucket_prefix = "${var.project_name}-"
  force_destroy = false
}

resource "aws_s3_bucket_versioning" "archive" {
  bucket = aws_s3_bucket.archive.id
  versioning_configuration {
    status = "Enabled"
  }
}

# Cost-control lifecycle for $30/mo starter budget:
# - Keep index/*.jsonl in S3 Standard (tiny text files for instant search)
# - Tier bundles/*.bin from Standard -> Glacier Deep Archive after 7 days
resource "aws_s3_bucket_lifecycle_configuration" "archive_cost_control" {
  bucket = aws_s3_bucket.archive.id

  rule {
    id     = "tier-bundles-for-30usd-budget"
    status = "Enabled"

    filter {
      prefix = "archive/bundles/"
    }

    transition {
      days          = 7
      storage_class = "DEEP_ARCHIVE"
    }
  }
}

resource "aws_budgets_budget" "monthly_cap" {
  name              = "${var.project_name}-monthly-30usd"
  budget_type       = "COST"
  limit_amount      = "30"
  limit_unit        = "USD"
  time_unit         = "MONTHLY"
  time_period_start = "2027-01-01_00:00"
}

# ---------------------------------------------------------------------------
# Always-On AWS Portal (EC2 t4g.small in default VPC, no NAT Gateway)
# ---------------------------------------------------------------------------

data "aws_vpc" "default" {
  default = true
}

data "aws_ami" "ubuntu_arm64" {
  most_recent = true
  owners      = ["099720109477"] # Canonical

  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-arm64-server-*"]
  }

  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }
}

resource "aws_security_group" "portal" {
  name        = "${var.project_name}-portal-sg"
  description = "Allow HTTP/HTTPS for NSW Traffic Camera Explorer Portal"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  ingress {
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

data "aws_iam_policy_document" "ec2_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "portal_ec2" {
  name               = "${var.project_name}-portal-ec2"
  assume_role_policy = data.aws_iam_policy_document.ec2_assume.json
}

resource "aws_iam_role_policy" "portal_s3" {
  name   = "${var.project_name}-portal-s3"
  role   = aws_iam_role.portal_ec2.id
  policy = data.aws_iam_policy_document.task_s3.json
}

resource "aws_iam_role_policy_attachment" "portal_ssm" {
  role       = aws_iam_role.portal_ec2.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_instance_profile" "portal" {
  name = "${var.project_name}-portal-profile"
  role = aws_iam_role.portal_ec2.name
}

resource "aws_instance" "portal" {
  ami                         = data.aws_ami.ubuntu_arm64.id
  instance_type               = "t4g.small"
  vpc_security_group_ids      = [aws_security_group.portal.id]
  iam_instance_profile        = aws_iam_instance_profile.portal.name
  associate_public_ip_address = true

  root_block_device {
    volume_size = 30
    volume_type = "gp3"
  }

  user_data = <<-EOF
    #!/bin/bash
    set -euxo pipefail
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y python3 python3-venv git ffmpeg curl debian-keyring debian-archive-keyring apt-transport-https

    # Install Caddy for automatic HTTPS reverse proxy
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | tee /etc/apt/sources.list.d/caddy-stable.list
    apt-get update
    apt-get install -y caddy

    # Clone and install nsw-cam-archive
    git clone https://github.com/HHH10378/cctv-nsw-aws.git /opt/cctv-nsw-aws
    cd /opt/cctv-nsw-aws
    python3 -m venv .venv
    .venv/bin/pip install --upgrade pip
    .venv/bin/pip install -e . pillow piexif boto3

    # Configure Explorer Web UI service
    cat >/etc/systemd/system/nsw-cam-web.service <<'UNIT'
    [Unit]
    Description=NSW Traffic Camera Explorer Web UI
    After=network-online.target
    Wants=network-online.target

    [Service]
    Type=simple
    WorkingDirectory=/opt/cctv-nsw-aws
    Environment="PYTHONPATH=src"
    Environment="EXPLORER_HOST=127.0.0.1"
    Environment="EXPLORER_PORT=8095"
    Environment="EXPLORER_AUTH_ENABLED=1"
    Environment="EXPLORER_ADMIN_USER=admin"
    Environment="EXPLORER_ADMIN_PASSWORD=${var.portal_admin_password}"
    Environment="ARCHIVE_S3_BUCKET=${aws_s3_bucket.archive.bucket}"
    ExecStart=/opt/cctv-nsw-aws/.venv/bin/python -m nsw_cam_archive.web
    Restart=always
    RestartSec=5

    [Install]
    WantedBy=multi-user.target
    UNIT

    # Configure 60s Collector service (uploads bundles to S3 and prunes old local bundles > 24h)
    cat >/usr/local/bin/nsw-cam-loop.sh <<'LOOP'
    #!/bin/bash
    cd /opt/cctv-nsw-aws
    export PYTHONPATH=src
    while true; do
      START=$(date +%s)
      .venv/bin/python -m nsw_cam_archive collect --cameras data/all_253.json --archive data/archive --once --rps 6.0 --s3-bucket "${aws_s3_bucket.archive.bucket}" --s3-prefix archive --worker-id ec2-portal || true
      find /opt/cctv-nsw-aws/data/archive/bundles -type f -name '*.bin' -mmin +360 -delete || true
      ELAPSED=$(( $(date +%s) - START ))
      SLEEP_FOR=$(( 60 - ELAPSED ))
      if [ "$SLEEP_FOR" -lt 1 ]; then SLEEP_FOR=1; fi
      sleep "$SLEEP_FOR"
    done
    LOOP
    chmod +x /usr/local/bin/nsw-cam-loop.sh

    cat >/etc/systemd/system/nsw-cam-collector.service <<'UNIT'
    [Unit]
    Description=NSW Traffic Camera 60s Collector
    After=network-online.target
    Wants=network-online.target

    [Service]
    Type=simple
    WorkingDirectory=/opt/cctv-nsw-aws
    ExecStart=/usr/local/bin/nsw-cam-loop.sh
    Restart=always
    RestartSec=10

    [Install]
    WantedBy=multi-user.target
    UNIT

    # Configure Caddy with automatic HTTPS via sslip.io (or custom domain) using IMDSv2
    IMDS_TOKEN=$(curl -s -X PUT "http://169.254.169.254/latest/api/token" -H "X-aws-ec2-metadata-token-ttl-seconds: 21600")
    PUBLIC_IP=$(curl -s -H "X-aws-ec2-metadata-token: $IMDS_TOKEN" http://169.254.169.254/latest/meta-data/public-ipv4)
    DOMAIN="${var.portal_domain}"
    if [ -z "$DOMAIN" ]; then
      DOMAIN="$${PUBLIC_IP}.sslip.io"
    fi
    cat >/etc/caddy/Caddyfile <<CADDY
    $${DOMAIN} {
      reverse_proxy 127.0.0.1:8095
    }
    :80 {
      reverse_proxy 127.0.0.1:8095
    }
    CADDY

    systemctl daemon-reload
    systemctl enable --now nsw-cam-web nsw-cam-collector caddy
  EOF

  tags = {
    Name = "${var.project_name}-portal"
  }
}

resource "aws_eip" "portal" {
  domain   = "vpc"
  instance = aws_instance.portal.id

  tags = {
    Name = "${var.project_name}-portal-eip"
  }
}

resource "aws_ecr_repository" "collector" {
  name                 = var.project_name
  image_tag_mutability = "IMMUTABLE"
  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_cloudwatch_log_group" "collector" {
  name              = "/ecs/${var.project_name}"
  retention_in_days = 14
}

resource "aws_ecs_cluster" "collector" {
  name = var.project_name
}

data "aws_iam_policy_document" "ecs_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "execution" {
  name               = "${var.project_name}-exec"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

resource "aws_iam_role_policy_attachment" "execution_default" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role" "task" {
  name               = "${var.project_name}-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

data "aws_iam_policy_document" "task_s3" {
  statement {
    actions   = ["s3:PutObject", "s3:GetObject", "s3:ListBucket"]
    resources = [aws_s3_bucket.archive.arn, "${aws_s3_bucket.archive.arn}/*"]
  }
}

resource "aws_iam_role_policy" "task_s3" {
  name   = "${var.project_name}-s3"
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.task_s3.json
}

resource "aws_ecs_task_definition" "collector" {
  family                   = var.project_name
  network_mode             = "awsvpc"
  requires_compatibilities = ["FARGATE"]
  cpu                      = "256"
  memory                   = "512"
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn

  container_definitions = jsonencode([
    {
      name        = "collector"
      image       = "${aws_ecr_repository.collector.repository_url}:pilot"
      essential   = true
      stopTimeout = 30
      command = [
        "collect",
        "--cameras", "data/pilot_20.json",
        "--archive", "/var/lib/nsw-cam-archive",
        "--once",
        "--s3-bucket", aws_s3_bucket.archive.bucket,
        "--s3-prefix", "archive",
        "--worker-id", "fargate-pilot"
      ]
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          awslogs-group         = aws_cloudwatch_log_group.collector.name
          awslogs-region        = var.aws_region
          awslogs-stream-prefix = "ecs"
        }
      }
    }
  ])
}
