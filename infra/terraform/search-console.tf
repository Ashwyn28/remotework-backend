# Keep this public TXT record in place to retain Search Console ownership.
resource "aws_route53_record" "google_search_console" {
  zone_id = data.aws_route53_zone.main.zone_id
  name    = var.domain_name
  type    = "TXT"
  ttl     = 300
  records = ["google-site-verification=C-XfUzXztOBDeGkbqlYEGIvRjRScsXmaPZ9cjaru__c"]
}
