variable "pages_package" {
  description = "Zip containing the frontend SvelteKit renderer, built by infra/deploy.sh."
  type        = string
  default     = "../../.local/build/pages.zip"
}

variable "serve_html" {
  description = "Route public pages to the renderer. Set false on the first apply to provision the renderer and its permissions before switching traffic."
  type        = bool
  default     = true
}

resource "aws_cloudwatch_log_group" "pages" {
  name              = "/aws/lambda/${var.project}-pages"
  retention_in_days = var.log_retention_days
}

resource "aws_iam_role" "pages" {
  name               = "${var.project}-pages"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

resource "aws_iam_role_policy" "pages_logs" {
  role = aws_iam_role.pages.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = ["${aws_cloudwatch_log_group.pages.arn}:*", "${aws_cloudwatch_log_group.pages_mu.arn}:*"]
    }]
  })
}

resource "aws_lambda_function" "pages" {
  function_name    = "${var.project}-pages"
  role             = aws_iam_role.pages.arn
  runtime          = "nodejs22.x"
  handler          = "handler.handler"
  architectures    = ["arm64"]
  filename         = var.pages_package
  source_code_hash = filebase64sha256(var.pages_package)
  memory_size      = 512
  timeout          = 15

  environment {
    variables = {
      SITE_ORIGIN = "https://${var.domain_name}"
    }
  }

  depends_on = [aws_iam_role_policy.pages_logs]
}

resource "aws_lambda_function_url" "pages" {
  function_name      = aws_lambda_function.pages.function_name
  authorization_type = "AWS_IAM"
}

resource "aws_lambda_permission" "pages_url" {
  statement_id           = "AllowCloudFrontFunctionUrl"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = aws_lambda_function.pages.function_name
  principal              = "cloudfront.amazonaws.com"
  source_arn             = aws_cloudfront_distribution.site.arn
  function_url_auth_type = "AWS_IAM"
}

resource "aws_lambda_permission" "pages_invoke" {
  statement_id             = "AllowCloudFrontInvokeViaUrl"
  action                   = "lambda:InvokeFunction"
  function_name            = aws_lambda_function.pages.function_name
  principal                = "cloudfront.amazonaws.com"
  source_arn               = aws_cloudfront_distribution.site.arn
  invoked_via_function_url = true
}

resource "aws_cloudfront_origin_access_control" "pages" {
  name                              = "${var.project}-pages"
  origin_access_control_origin_type = "lambda"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

resource "aws_cloudfront_cache_policy" "pages" {
  name        = "${var.project}-pages"
  min_ttl     = 0
  default_ttl = 0
  max_ttl     = 300

  parameters_in_cache_key_and_forwarded_to_origin {
    enable_accept_encoding_gzip   = true
    enable_accept_encoding_brotli = true

    cookies_config {
      cookie_behavior = "none"
    }

    headers_config {
      header_behavior = "none"
    }

    query_strings_config {
      query_string_behavior = "none"
    }
  }
}
