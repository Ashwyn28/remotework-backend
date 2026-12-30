# TXT values share one record set. Keep the first to retain Search Console ownership; the second
# authorises ImprovMX to forward the domain's mail.
resource "aws_route53_record" "google_search_console" {
  zone_id = data.aws_route53_zone.main.zone_id
  name    = var.domain_name
  type    = "TXT"
  ttl     = 300
  records = [
    "google-site-verification=C-XfUzXztOBDeGkbqlYEGIvRjRScsXmaPZ9cjaru__c",
    "v=spf1 include:spf.improvmx.com ~all",
  ]
}
