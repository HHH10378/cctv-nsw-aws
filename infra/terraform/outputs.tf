output "archive_s3_bucket" {
  value = aws_s3_bucket.archive.bucket
}

output "ecr_repository_url" {
  value = aws_ecr_repository.collector.repository_url
}

output "ecs_cluster_name" {
  value = aws_ecs_cluster.collector.name
}

output "collector_task_definition_arn" {
  value = aws_ecs_task_definition.collector.arn
}
