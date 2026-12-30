# The Mauritius edition: its own address, distribution, static files and page renderer. The sync,
# accounts API and agent are the UK site's; the API and agent tell the editions apart by the
# X-Site-Region header each distribution sets on its origins.
#
# Its data is in the shared data bucket under mu/, which the distribution hides with an origin path.

variable "mu_domain_name" {
  description = "Address the Mauritius edition is served on."
  type        = string
  default     = "mu.orbbits.io"
}

variable "mu_agent_limit_site_per_day" {
  description = "Chat agent model calls allowed for the Mauritius site per UTC day, counted apart from the UK's."
  type        = number
  default     = 500
}

variable "mu_sync_schedule" {
  description = "When the Mauritius listings sync runs, in Indian/Mauritius time."
  type        = string
  default     = "cron(0 6 * * ? *)"
}

variable "pages_mu_package" {
  description = "Zip containing the Mauritius build's renderer, built by infra/deploy.sh."
  type        = string
  default     = "../../.local/build/pages-mu.zip"
}

resource "aws_scheduler_schedule" "sync_mu" {
  name                         = "${var.project}-daily-sync-mu"
  schedule_expression          = var.mu_sync_schedule
  schedule_expression_timezone = "Indian/Mauritius"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_function.sync.arn
    role_arn = aws_iam_role.scheduler.arn
    input    = jsonencode({ region = "mu" })
    retry_policy {
      maximum_retry_attempts = 2
    }
  }
}

# storage.tf applies the same privacy, ownership, encryption and access rules as the UK bucket's
resource "aws_s3_bucket" "site_mu" {
  bucket = "${var.project}-site-mu-${local.account_id}"
}

# --- Page renderer --------------------------------------------------------------------

resource "aws_cloudwatch_log_group" "pages_mu" {
  name              = "/aws/lambda/${var.project}-pages-mu"
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "pages_mu" {
  function_name    = "${var.project}-pages-mu"
  role             = aws_iam_role.pages.arn
  runtime          = "nodejs22.x"
  handler          = "handler.handler"
  architectures    = ["arm64"]
  filename         = var.pages_mu_package
  source_code_hash = filebase64sha256(var.pages_mu_package)
  memory_size      = 512
  timeout          = 15

  environment {
    variables = {
      SITE_ORIGIN = "https://${var.mu_domain_name}"
    }
  }

  depends_on = [aws_iam_role_policy.pages_logs, aws_cloudwatch_log_group.pages_mu]
}

resource "aws_lambda_function_url" "pages_mu" {
  function_name      = aws_lambda_function.pages_mu.function_name
  authorization_type = "AWS_IAM"
}

resource "aws_lambda_permission" "pages_mu_url" {
  statement_id           = "AllowCloudFrontFunctionUrl"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = aws_lambda_function.pages_mu.function_name
  principal              = "cloudfront.amazonaws.com"
  source_arn             = aws_cloudfront_distribution.site_mu.arn
  function_url_auth_type = "AWS_IAM"
}

resource "aws_lambda_permission" "pages_mu_invoke" {
  statement_id             = "AllowCloudFrontInvokeViaUrl"
  action                   = "lambda:InvokeFunction"
  function_name            = aws_lambda_function.pages_mu.function_name
  principal                = "cloudfront.amazonaws.com"
  source_arn               = aws_cloudfront_distribution.site_mu.arn
  invoked_via_function_url = true
}

# --- Certificate, distribution and DNS ------------------------------------------------

resource "aws_acm_certificate" "site_mu" {
  provider          = aws.us_east_1
  domain_name       = var.mu_domain_name
  validation_method = "DNS"
  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_route53_record" "certificate_validation_mu" {
  for_each = {
    for option in aws_acm_certificate.site_mu.domain_validation_options : option.domain_name => option
  }
  zone_id = data.aws_route53_zone.main.zone_id
  name    = each.value.resource_record_name
  type    = each.value.resource_record_type
  records = [each.value.resource_record_value]
  ttl     = 300
}

resource "aws_acm_certificate_validation" "site_mu" {
  provider                = aws.us_east_1
  certificate_arn         = aws_acm_certificate.site_mu.arn
  validation_record_fqdns = [for record in aws_route53_record.certificate_validation_mu : record.fqdn]
}

resource "aws_cloudfront_distribution" "site_mu" {
  enabled         = true
  is_ipv6_enabled = true
  http_version    = "http2and3"
  comment         = "${var.project}: Mauritius edition"
  aliases         = [var.mu_domain_name]
  # unlike the UK's class, this one includes the African edge locations nearest Mauritius
  price_class = "PriceClass_200"

  origin {
    origin_id                = local.site_origin
    domain_name              = aws_s3_bucket.site_mu.bucket_regional_domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.s3.id
  }

  origin {
    origin_id                = local.data_origin
    domain_name              = aws_s3_bucket.data.bucket_regional_domain_name
    origin_path              = "/mu"
    origin_access_control_id = aws_cloudfront_origin_access_control.s3.id
  }

  origin {
    origin_id   = local.api_origin
    domain_name = local.api_domain
    custom_origin_config {
      http_port              = 80
      https_port             = 443
      origin_protocol_policy = "https-only"
      origin_ssl_protocols   = ["TLSv1.2"]
    }
    custom_header {
      name  = "X-Origin-Verify"
      value = random_password.origin_secret.result
    }
    custom_header {
      name  = "X-Site-Region"
      value = "mu"
    }
  }

  origin {
    origin_id   = local.agent_origin
    domain_name = local.agent_domain
    custom_origin_config {
      http_port              = 80
      https_port             = 443
      origin_protocol_policy = "https-only"
      origin_ssl_protocols   = ["TLSv1.2"]
      origin_read_timeout    = 30
    }
    custom_header {
      name  = "X-Origin-Verify"
      value = random_password.origin_secret.result
    }
    custom_header {
      name  = "X-Site-Region"
      value = "mu"
    }
  }

  origin {
    origin_id                = local.pages_origin
    domain_name              = trimsuffix(trimprefix(aws_lambda_function_url.pages_mu.function_url, "https://"), "/")
    origin_access_control_id = aws_cloudfront_origin_access_control.pages.id
    custom_origin_config {
      http_port              = 80
      https_port             = 443
      origin_protocol_policy = "https-only"
      origin_ssl_protocols   = ["TLSv1.2"]
    }
  }

  default_cache_behavior {
    target_origin_id           = local.pages_origin
    viewer_protocol_policy     = "redirect-to-https"
    allowed_methods            = ["GET", "HEAD"]
    cached_methods             = ["GET", "HEAD"]
    compress                   = true
    cache_policy_id            = aws_cloudfront_cache_policy.pages.id
    response_headers_policy_id = aws_cloudfront_response_headers_policy.security.id
  }

  dynamic "ordered_cache_behavior" {
    for_each = ["/_app/*", "/icon-*.png", "/robots.txt", "/site.webmanifest"]
    content {
      path_pattern               = ordered_cache_behavior.value
      target_origin_id           = local.site_origin
      viewer_protocol_policy     = "redirect-to-https"
      allowed_methods            = ["GET", "HEAD"]
      cached_methods             = ["GET", "HEAD"]
      compress                   = true
      cache_policy_id            = data.aws_cloudfront_cache_policy.optimized.id
      response_headers_policy_id = aws_cloudfront_response_headers_policy.security.id
    }
  }

  dynamic "ordered_cache_behavior" {
    for_each = ["/data/*", "/static/*"]
    content {
      path_pattern               = ordered_cache_behavior.value
      target_origin_id           = local.data_origin
      viewer_protocol_policy     = "redirect-to-https"
      allowed_methods            = ["GET", "HEAD"]
      cached_methods             = ["GET", "HEAD"]
      compress                   = true
      cache_policy_id            = data.aws_cloudfront_cache_policy.optimized.id
      response_headers_policy_id = aws_cloudfront_response_headers_policy.security.id
    }
  }

  # the agent must come before /api/* so it wins
  ordered_cache_behavior {
    path_pattern               = "/api/agent*"
    target_origin_id           = local.agent_origin
    viewer_protocol_policy     = "redirect-to-https"
    allowed_methods            = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods             = ["GET", "HEAD"]
    compress                   = true
    cache_policy_id            = data.aws_cloudfront_cache_policy.disabled.id
    origin_request_policy_id   = data.aws_cloudfront_origin_request_policy.all_except_host.id
    response_headers_policy_id = aws_cloudfront_response_headers_policy.security.id
  }

  ordered_cache_behavior {
    path_pattern               = "/api/*"
    target_origin_id           = local.api_origin
    viewer_protocol_policy     = "redirect-to-https"
    allowed_methods            = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods             = ["GET", "HEAD"]
    compress                   = true
    cache_policy_id            = data.aws_cloudfront_cache_policy.disabled.id
    origin_request_policy_id   = data.aws_cloudfront_origin_request_policy.all_except_host.id
    response_headers_policy_id = aws_cloudfront_response_headers_policy.security.id
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    acm_certificate_arn      = aws_acm_certificate_validation.site_mu.certificate_arn
    ssl_support_method       = "sni-only"
    minimum_protocol_version = "TLSv1.2_2021"
  }
}

resource "aws_s3_bucket_policy" "site_mu" {
  bucket     = aws_s3_bucket.site_mu.id
  policy     = data.aws_iam_policy_document.cloudfront_reads["site_mu"].json
  depends_on = [aws_s3_bucket_public_access_block.private]
}

resource "aws_route53_record" "site_mu" {
  for_each = toset(["A", "AAAA"])
  zone_id  = data.aws_route53_zone.main.zone_id
  name     = var.mu_domain_name
  type     = each.value
  alias {
    name                   = aws_cloudfront_distribution.site_mu.domain_name
    zone_id                = aws_cloudfront_distribution.site_mu.hosted_zone_id
    evaluate_target_health = false
  }
}
