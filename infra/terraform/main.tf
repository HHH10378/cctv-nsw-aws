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
# - Tier bundles/*.bin from Standard -> Glacier Instant Retrieval (day 2) -> Glacier Deep Archive (day 7)
resource "aws_s3_bucket_lifecycle_configuration" "archive_cost_control" {
  bucket = aws_s3_bucket.archive.id

  rule {
    id     = "tier-bundles-for-30usd-budget"
    status = "Enabled"

    filter {
      prefix = "archive/bundles/"
    }

    transition {
      days          = 2
      storage_class = "GLACIER_IR"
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
