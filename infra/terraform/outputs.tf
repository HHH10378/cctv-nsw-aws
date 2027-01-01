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

output "portal_instance_id" {
  value = aws_instance.portal.id
}

output "portal_public_ip" {
  value = aws_instance.portal.public_ip
}

output "portal_https_url" {
  value = var.portal_domain != "" ? "https://${var.portal_domain}" : "https://${aws_instance.portal.public_ip}.sslip.io"
}

output "portal_http_url" {
  value = "http://${aws_instance.portal.public_ip}"
}
