"""The Mauritius edition: location, pay, fetchers and the board. Offline."""
import json
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest import mock

from jobfeed import board, classify, salary, sources
from jobfeed.regions import MU, UK
from jobfeed.sources import Role, SourceError
from jobfeed.storage import DirStore


def role(location="Ebene", title="Software Engineer", workplace="", country="", **extra):
    values = dict(
        source_id=f"x:{title}:{location}:{workplace}:{country}",
        title=title,
        location=location,
        department="",
        url="https://jobs.example/1",
        apply_url="https://jobs.example/1",
        posted_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
        workplace=workplace,
        country=country,
        salary="",
        description="Build things.",
    )
    values.update(extra)
    return Role(**values)


class LocationTests(unittest.TestCase):
    def assert_all(self, expected, *locations, **extra):
        for location in locations:
            with self.subTest(location=location):
                self.assertEqual(classify.mauritius(role(location, **extra)), expected)

    def test_places_in_mauritius(self):
        self.assert_all(
            "local", "Mauritius", "Ebene", "Ébène, Mauritius", "Port Louis", "Port-Louis", "Quatre Bornes",
            "Curepipe", "Vacoas-Phoenix", "Plaines Wilhems", "London; Mauritius", "Île Maurice",
        )

    def test_ambiguous_town_names_need_a_mauritius_signal(self):
        self.assert_all("", "Phoenix", "Phoenix, AZ", "Moka", "Rose Hill", "Grand Bay", "Cybercity, Gurgaon", "Flacq")
        self.assert_all("local", "Phoenix", "Moka", "Rose Hill", "Grand Baie", country="MU")
        self.assert_all("local", "Phoenix, Mauritius", "Moka, Mauritius")

    def test_a_site_naming_another_country_overrules_a_town(self):
        self.assert_all("", "Ebene", country="FR")

    def test_remote_roles_open_to_mauritius(self):
        self.assert_all(
            "remote", "Remote - Worldwide", "Home based - Worldwide", "Home based - EMEA", "Remote, Africa",
            "Remote (Global)", "Anywhere", "Home based - Europe, Middle East and Africa", "Remote - EMEA / Americas",
            "Remote, US; Remote, EMEA", "Fully remote - anywhere in the world",
        )
        self.assert_all("remote", "Worldwide", "EMEA", workplace="remote")

    def test_remote_roles_that_are_not_open(self):
        self.assert_all(
            "", "Remote", "Remote - Europe", "Remote - UK", "Remote, US", "Remote - South Africa",
            "Remote - North America", "Remote - Anywhere in the US", "Remote - Germany (EMEA)",
            "Europe Remote", "Home based - Americas", "EMEA; United Kingdom; Germany",
        )
        self.assert_all("", "EMEA", "Global")  # no sign the role is remote
        self.assert_all("", "Remote - EMEA", workplace="hybrid")
        self.assert_all("", "Remote - Worldwide", title="Engineer (US only)")

    def test_a_named_building_job_counts_despite_its_team_name(self):
        for title in ("Software Engineer - Finance transformation", "Full Stack Developer - Financial Services Consultant",
                      "Consultant - Security Operations (Splunk Engineer)"):
            self.assertTrue(classify.is_engineering(title, MU), title)
            self.assertFalse(classify.is_engineering(title, UK), title)
        self.assertFalse(classify.is_engineering("Manager - Cloud Consulting", MU))

    def test_categories_are_engineering_or_data(self):
        self.assertEqual(classify.category("Développeur Java", region=MU), "engineering")
        self.assertEqual(classify.category("Data Engineer", region=MU), "data")
        self.assertEqual(classify.category("Developer Relations Engineer", region=MU), "engineering")
        self.assertEqual(classify.category("UX Designer - Developer experience", region=MU), "")
        self.assertEqual(classify.category("Senior Developer Relations, Twitter Brand Rep", region=MU), "")
        self.assertEqual(classify.seniority("Développeur stagiaire", MU), "junior")

    def test_it_build_and_run_titles_count_for_jobs_in_mauritius(self):
        for title in (
            "Network Administrator", "System Administrator", "IT Officer", "IT Helpdesk Technician", "Data Analyst",
            "Senior Systems Operator", "Systems Implementer", "Core Infrastructure Consultant", "Field Service Engineer",
            "Manager - Cloud - Tech Consulting", "Consultant - VAPT - Technology Consulting", "Smart Automation Consultant",
            "Associate Information Security Officer", "Administrateur Système", "Testeur QA",
            "Assistant to Senior Consultant - Full Stack .NET Developer - Consulting",
            "DevOps Consultant", "SOC Analyst", "Technical Support Engineer", "Oracle DBA", "Ingénieur support",
            "Technicien support informatique", "IT Manager", "Head of IT", "Software Tester", "QA Automation Tester",
            "Manager - Cloud & Digital Transformation",
            "Senior Manager / Associate Director - Cyber Transformation&Resilience",
        ):
            with self.subTest(title=title):
                self.assertTrue(classify.is_engineering(title, MU, local=True))
                self.assertFalse(classify.is_engineering(title, UK, local=True))
        for title in (
            "IT Service Desk Agent (French Speaking)", "IT Customer Service Analyst", "Payroll Senior Analyst",
            "Financial Analyst", "Security Compliance Analyst", "Cloud Sales Manager", "IT Recruiter",
            "Service Delivery Manager", "Business Analyst",
            "Project Manager - Cloud Migration", "Client Relationship Manager, Cloud", "Manager, Customer Service (Cloud)",
            "Consultant - Cloud Accounting", "Cloud Kitchen Manager", "Taste Tester", "Infrastructure Consultant (Roads)",
            "Assistant Manager - Data and AI Transformation - Tech Consulting - EY Mauritius", "Head of IT Sales",
        ):
            with self.subTest(title=title):
                self.assertFalse(classify.is_engineering(title, MU, local=True))
        self.assertFalse(classify.is_engineering("Network Administrator", MU))  # not for remote roles

    def test_naming_mauritius_beats_another_country(self):
        self.assert_all("local", "London; Port Louis, Mauritius", "Mauritius; London", "Ebene, Mauritius",
                        country="United Kingdom")
        self.assert_all("", "Ebene", "Port Louis", country="FR")

    def test_remote_roles_that_say_where_you_must_live(self):
        for text in (
            "What you bring\n\nLocated in EU region", "You must be based in the UK.", "• Based in the United States",
            "Candidates need to be located within Europe to apply.",
            "You must be based in the US (anywhere).", "Must be located in the UK, anywhere",
            "You must be based in the UK / worldwide travel required",
            "You must be based in the EU\n\nAfrica is our next market",
        ):
            with self.subTest(text=text):
                self.assertEqual(classify.mauritius(role("Remote, EMEA", workplace="remote", description=text)), "")
        for text in (
            "This is a remote role based in the EMEA region", "Our company is based in the UK and hires everywhere.",
            "You must be located in the EU or EMEA.", "You must be based in Europe or Africa.",
            "You are based in Europe, the Middle East or Africa",
            "Must be located in Europe, Middle East or Africa (EMEA)",
        ):
            with self.subTest(text=text):
                self.assertEqual(classify.mauritius(role("Home based - EMEA", description=text)), "remote")

    def test_assistant_grades_are_below_manager_and_senior(self):
        for title in ("Assistant Manager - Technology", "Assistant to Senior Consultant - .NET Developer"):
            self.assertEqual(classify.seniority(title, MU), "mid", title)
        self.assertEqual(classify.seniority("Assistant Manager - Technology"), "manager")  # UK unchanged

    def test_french_titles_count_only_for_mauritius(self):
        for title in ("Développeur Java", "Ingénieur DevOps", "Développeuse Full Stack"):
            self.assertTrue(classify.is_engineering(title, MU), title)
        self.assertFalse(classify.is_engineering("Développeur Java", UK))


class SalaryTests(unittest.TestCase):
    def read(self, text):
        return salary.from_text(text, MU)

    def test_reads_posted_monthly_pay(self):
        self.assertEqual(self.read("Salary: Rs 51,000 to Rs 75,000 per month"), "Rs 51k – Rs 75k")
        self.assertEqual(self.read("MUR 60,000 - 80,000"), "Rs 60k – Rs 80k")
        self.assertEqual(self.read("Rs60k–Rs90k"), "Rs 60k – Rs 90k")
        self.assertEqual(self.read("Between Rs. 45,500 and Rs. 60,000 monthly"), "Rs 45.5k – Rs 60k")
        self.assertEqual(self.read("45,000 - 65,000 MUR"), "Rs 45k – Rs 65k")
        self.assertEqual(self.read("Basic salary: Rs 55,000"), "Rs 55k")

    def test_converts_annual_pay_to_monthly(self):
        self.assertEqual(self.read("MUR 720,000 - 1,200,000 per annum"), "Rs 60k – Rs 100k")
        self.assertEqual(self.read("Annual salary of Rs 900,000"), "Rs 75k")

    def test_ignores_what_is_not_monthly_pay(self):
        for text in (
            "Assets of Rs 5 billion to Rs 8 billion",
            "Transport allowance Rs 15,000",
            "Salary plus Rs 3,000 to Rs 5,000 petrol",
            "Rs 500 - Rs 800 per hour",
            "MUR 900,000 - 1,200,000",  # too big for a month and no period given
            "£60,000 - £90,000",
            "Errors 40,000 - 50,000 per month",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.read(text), "")

    def test_ranges_that_are_not_pay(self):
        for text in (
            "Medical insurance cover of Rs 100,000 to Rs 500,000",
            "Performance bonus: Rs 20,000 to Rs 50,000",
            "Transport allowance Rs 10,000 - Rs 15,000 per month",
            "Rs 10,000 - Rs 15,000 transport allowance",
            "Manage a budget of Rs 200,000 - Rs 500,000",
            "Loan facility of Rs 100,000 to Rs 300,000",
            "We process Rs 100,000 to Rs 300,000 of orders",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.read(text), "")
        self.assertEqual(self.read("Salary: Rs 50,000 - Rs 70,000 plus bonus"), "Rs 50k – Rs 70k")

    def test_other_annual_things_do_not_make_pay_yearly(self):
        self.assertEqual(self.read("22 days annual leave. Salary: Rs 150,000"), "Rs 150k")
        self.assertEqual(self.read("Annual leave; basic salary Rs 240,000 plus benefits"), "Rs 240k")
        self.assertEqual(self.read("Salary Rs 60,000 to Rs 80,000 with annual bonus"), "Rs 60k – Rs 80k")
        self.assertEqual(self.read("Annual salary of Rs 900,000"), "Rs 75k")

    def test_spaces_between_thousands(self):
        self.assertEqual(self.read("Rs 60 000 - Rs 80 000"), "Rs 60k – Rs 80k")

    def test_structured_pay(self):
        self.assertEqual(sources.salary_text(60000, 90000, "MUR", "month", MU), "Rs 60k – Rs 90k")
        self.assertEqual(sources.salary_text(720000, 1080000, "MUR", "per-year-salary", MU), "Rs 60k – Rs 90k")
        self.assertEqual(sources.salary_text(60000, 90000, "GBP", "year", MU), "")
        self.assertEqual(sources.salary_text(100, 200, "MUR", "hour", MU), "")

    def estimate(self, level, title="Software Engineer"):
        return salary.estimate(level, "engineering", "x", "ai", "Ebene", market=MU, title=title)

    def test_estimates_follow_the_published_guide(self):
        self.assertEqual(
            [self.estimate(level) for level in ("junior", "mid", "senior", "staff")],
            ["Rs 25k – Rs 40k", "Rs 45k – Rs 70k", "Rs 80k – Rs 150k", "Rs 80k – Rs 150k"],
        )
        for title in ("Senior Data Engineer", "Cloud Engineer", "DevOps Engineer", "Développeur Java"):
            self.assertNotEqual(self.estimate("mid", title), "", title)

    def test_it_support_has_its_own_lower_band(self):
        for title in ("IT Helpdesk Technician", "System Administrator", "IT Officer"):
            self.assertEqual(self.estimate("mid", title), "Rs 20k – Rs 40k", title)

    def test_other_titles_outside_the_guide_get_no_estimate(self):
        for title in (
            "Technical Support Engineer", "DevOps Consultant",
            "Consultant - Security Operations (Splunk Engineer)", "IT Manager", "Data Analyst", "Civil Engineer",
            "Mechanical Engineer",
        ):
            with self.subTest(title=title):
                self.assertEqual(self.estimate("mid", title), "")

    def test_no_published_figure_means_no_estimate(self):
        self.assertEqual(self.estimate("manager"), "")
        self.assertEqual(self.estimate(""), "")


class FetcherTests(unittest.TestCase):
    def test_workday_reads_a_town_filter_and_confirms_the_country(self):
        facets = {"facets": [{"facetParameter": "locations", "values": [{"descriptor": "Moka", "id": "moka"}]}]}
        page = {"total": 2, "jobPostings": [
            {"title": "Software Engineer", "externalPath": "/job/Moka/A_1", "locationsText": "Moka", "bulletFields": ["1"]},
            {"title": "Data Engineer", "externalPath": "/job/Moka/B_2", "locationsText": "Moka", "bulletFields": ["2"]},
        ]}

        def detail(country):
            return {"jobPostingInfo": {"startDate": "2026-12-01", "jobDescription": "<p>Code.</p>", "canApply": True,
                                       "jobRequisitionLocation": {"country": {"descriptor": country}}}}

        replies = [facets, page, detail("Mauritius"), detail("India")]
        with mock.patch.object(sources, "get_json", side_effect=replies) as get, mock.patch.object(sources.time, "sleep"):
            (found,) = sources.fetch("workday", "pwc.wd3:pwc:Site:Moka", MU)

        self.assertEqual(get.call_args_list[1].args[1]["appliedFacets"], {"locations": ["moka"]})
        self.assertEqual((found.country, found.location, found.description), ("MU", "Moka", "Code."))
        self.assertTrue(get.call_args_list[2].args[0].endswith("/wday/cxs/pwc/Site/job/Moka/A_1"))

    def test_workday_does_not_drop_a_role_when_the_site_is_busy(self):
        facets = {"facets": [{"facetParameter": "locations", "values": [{"descriptor": "Moka", "id": "moka"}]}]}
        path = "/job/Moka/Eng_640412WD"  # a job number with 404 in it is not a 404 reply
        page = {"total": 1, "jobPostings": [{"title": "Software Engineer", "externalPath": path}]}
        for status, expected in (("HTTP Error 429: Too Many Requests", SourceError), ("HTTP Error 404: Not Found", None)):
            reply = f"https://x.wd3.myworkdayjobs.com/wday/cxs/x/Site{path}: {status}"
            with mock.patch.object(sources, "get_json", side_effect=[facets, page, SourceError(reply)]), \
                    mock.patch.object(sources.time, "sleep"):
                if expected:
                    with self.assertRaises(expected):
                        sources.fetch("workday", "x.wd3:x:Site:Moka", MU)
                else:
                    self.assertEqual(sources.fetch("workday", "x.wd3:x:Site:Moka", MU), [])

    def test_workday_reads_every_page_outside_the_uk(self):
        facets = {"facets": [{"facetParameter": "locationCountry", "values": [{"descriptor": "Mauritius", "id": "mu"}]}]}

        def page(start, total):
            return {"total": total, "jobPostings": [
                {"title": "Accountant", "externalPath": f"/job/Ebene/A_{n}", "bulletFields": [str(n)]}
                for n in range(start, start + 20)]}

        replies = [facets, page(0, 45), page(20, 0), {"total": 0, "jobPostings": page(40, 0)["jobPostings"][:5]}]
        with mock.patch.object(sources, "get_json", side_effect=replies), mock.patch.object(sources.time, "sleep"):
            self.assertEqual(len(sources.fetch("workday", "x.wd1:x:Site", MU)), 45)

    def test_oracle_asks_for_mauritius(self):
        first = {"items": [{"locationsFacet": [{"Name": "Mauritius", "Id": 7}]}]}
        page = {"items": [{"requisitionList": [
            {"Id": 1, "Title": "Software Engineer", "PrimaryLocation": "Mauritius", "PrimaryLocationCountry": "MU"}]}]}
        with mock.patch.object(sources, "get_json", side_effect=[first, page]) as get, \
                mock.patch.object(sources.time, "sleep"):
            (found,) = sources.fetch("oracle", "a.example:CX", MU)
        self.assertIn("locationId=7,", get.call_args_list[1].args[0])
        self.assertEqual((found.country, classify.mauritius(found)), ("Mauritius", "local"))

    def test_successfactors_reads_rows_and_role_pages(self):
        search = """<table><tr class="data-row">
            <a href="/ey/job/Ebene-Cloud-Engineer/55/" class="jobTitle-link">Cloud Engineer &amp; Lead</a>
            <span class="jobLocation">
                Ebene, MU
            </span></tr><tr class="data-row">
            <a href="/ey/job/Paris-Engineer/56/" class="jobTitle-link">Engineer</a>
            <span class="jobLocation">Paris, FR</span></tr></table>"""
        page = """<meta itemprop="datePosted" content="Sat Dec 19 02:01:00 UTC 2026">
            <span class="jobdescription"><p><span>Run the cloud.</span></p><p>Salary MUR 90,000</p></span><span>footer</span>"""
        with mock.patch.object(sources, "get_text", side_effect=[search, page]), mock.patch.object(sources.time, "sleep"):
            (found,) = sources.fetch("successfactors", "careers.ey.com:ey", MU)
        self.assertEqual(found.source_id, "successfactors:careers.ey.com:55")
        self.assertEqual((found.title, found.location, found.country), ("Cloud Engineer & Lead", "Ebene", "MU"))
        self.assertEqual(found.url, "https://careers.ey.com/ey/job/Ebene-Cloud-Engineer/55/")
        self.assertEqual(found.posted_at.date().isoformat(), "2026-12-19")
        self.assertEqual(found.description, "Run the cloud.\n\nSalary MUR 90,000")

    def test_wpjobs_skips_stale_openings(self):
        fresh = (datetime.now(timezone.utc) - timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%S")
        jobs = [
            {"id": 1, "date_gmt": fresh, "link": "https://x.mu/jobs/a/", "title": {"rendered": "Software Developer"},
             "content": {"rendered": "<p>Code.</p>"}},
            {"id": 2, "date_gmt": "2021-03-09T00:00:00", "link": "https://x.mu/jobs/b/", "title": {"rendered": "Old"}},
        ]
        with mock.patch.object(sources, "get_json", return_value=jobs):
            (found,) = sources.fetch("wpjobs", "x.mu", MU)
        self.assertEqual((found.title, found.location, found.country), ("Software Developer", "Mauritius", "MU"))

    def test_jobrss_reads_items_and_skips_stale_ones(self):
        fresh = (datetime.now(timezone.utc) - timedelta(days=10)).strftime("%a, %d %b %Y %H:%M:%S +0000")
        feed = f"""<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
          <item><title>Java Developer</title><link>https://x.mu/jobs/java/</link><pubDate>{fresh}</pubDate>
            <content:encoded><![CDATA[<p>Java.</p>]]></content:encoded></item>
          <item><title>Old Developer</title><link>https://x.mu/jobs/old/</link>
            <pubDate>Sat, 11 Jan 2020 04:32:46 +0000</pubDate></item>
        </channel></rss>""".encode()
        with mock.patch.object(sources, "_request", return_value=feed):
            (found,) = sources.fetch("jobrss", "x.mu:jobs", MU)
        self.assertEqual((found.title, found.description, found.url), ("Java Developer", "Java.", "https://x.mu/jobs/java/"))


class ClosingDateTests(unittest.TestCase):
    def test_expired_openings_are_dropped(self):
        def item(slug, day):
            return (f'<div class="job-offer-item-wrapper technology"><a href="https://x.mu/job/{slug}/">More</a>'
                    f'<p>Closing date:  {day:%B %d, %Y}</p></div>')

        today = datetime.now(timezone.utc)
        page = item("open", today) + item("shut", today - timedelta(days=1))
        posted = today.strftime("%a, %d %b %Y %H:%M:%S +0000")
        feed = ("<rss><channel>" + "".join(
            f"<item><title>{slug}</title><link>https://x.mu/job/{slug}/</link><pubDate>{posted}</pubDate></item>"
            for slug in ("open", "shut")) + "</channel></rss>").encode()
        with mock.patch.object(sources, "get_text", return_value=page), \
                mock.patch.object(sources, "_request", return_value=feed):
            self.assertEqual([r.title for r in sources.fetch("jobrss", "x.mu:job:closing", MU)], ["open"])
        with mock.patch.object(sources, "get_text", return_value="<p>new layout</p>"), self.assertRaises(SourceError):
            sources.fetch("jobrss", "x.mu:job:closing", MU)


class TeamtailorTests(unittest.TestCase):
    def test_reads_locations_from_the_rss_feed(self):
        feed = b"""<rss xmlns:tt="https://teamtailor.com/locations"><channel><item>
          <title>Software Developer</title><link>https://c.example/jobs/1</link><guid>g1</guid>
          <pubDate>Mon, 07 Dec 2026 11:56:39 +0100</pubDate><remoteStatus>hybrid</remoteStatus>
          <description>&lt;p&gt;Code.&lt;/p&gt;</description><tt:department>IT</tt:department>
          <tt:locations><tt:location><tt:city>Malaga</tt:city><tt:country>Spain</tt:country></tt:location>
          <tt:location><tt:city>Ebene</tt:city><tt:country>Mauritius</tt:country></tt:location></tt:locations>
        </item></channel></rss>"""
        with mock.patch.object(sources, "_request", return_value=feed):
            (found,) = sources.fetch("teamtailor", "c.example", MU)
        self.assertEqual(found.location, "Malaga, Spain; Ebene, Mauritius")
        self.assertEqual((found.country, found.workplace, found.description), ("Mauritius", "hybrid", "Code."))
        self.assertEqual(classify.mauritius(found), "local")


class ChangedPageTests(unittest.TestCase):
    def test_successfactors_tells_no_results_from_a_new_layout(self):
        changed = "<html><title>Search results</title><div class='new-card'>Engineer</div></html>"
        with mock.patch.object(sources, "get_text", return_value=changed):
            with self.assertRaises(SourceError):
                sources.fetch("successfactors", "careers.ey.com:ey", MU)
        empty = '<div id="noresults">There are currently no open positions matching "Mauritius".</div>'
        with mock.patch.object(sources, "get_text", return_value=empty):
            self.assertEqual(sources.fetch("successfactors", "careers.ey.com:ey", MU), [])


    def test_frci_and_esokia_say_when_their_layout_changes(self):
        for name, board_name, page in (
            ("frci", "www.frci.net", '<div class="joblisting-new">Engineer</div>'),
            ("esokia", "esokia.com", '<a href="/fr/jobs/dev">x</a><h2>3<!-- --> <!-- -->Postes à pourvoir</h2> carriere'),
        ):
            with self.subTest(name=name), mock.patch.object(sources, "get_text", return_value=page):
                with self.assertRaises(SourceError):
                    sources.fetch(name, board_name, MU)
        listing = '<a href="/fr/carriere/dev">x</a>'
        with mock.patch.object(sources, "get_text", side_effect=[listing, "<h1>new layout</h1>"]), \
                mock.patch.object(sources.time, "sleep"), self.assertRaises(SourceError):
            sources.fetch("esokia", "esokia.com", MU)
        for name, board_name, page in (
            ("frci", "www.frci.net", "<p>There are no current vacancies.</p>"),
            ("esokia", "esokia.com", "<h2>0<!-- --> <!-- -->Postes à pourvoir</h2>"),
        ):
            with self.subTest(name=name), mock.patch.object(sources, "get_text", return_value=page):
                self.assertEqual(sources.fetch(name, board_name, MU), [])


class BoardTests(unittest.TestCase):
    COMPANIES = [
        {"name": "Local Co", "industry": "telecoms", "ats": "greenhouse", "board": "local", "website": "https://l.example"},
        {"name": "Far Co", "industry": "ai", "ats": "ashby", "board": "far", "website": "https://f.example",
         "remote_only": True},
        {"name": "Quiet Co", "industry": "ai", "ats": "ashby", "board": "quiet", "website": "https://q.example",
         "remote_only": True},
    ]

    def build(self, roles, **options):
        store = DirStore(tempfile.mkdtemp())
        for stem in ("local-co", "far-co"):
            store.write(f"static/logos/{stem}.png", b"png", "image/png", "")

        def fake_fetch(ats, name, region):
            self.assertIs(region, MU)
            return roles.get(name, [])

        with mock.patch.object(board, "fetch", side_effect=fake_fetch), \
                mock.patch.object(board, "find_logo", return_value=None):
            result = board.build(store, self.COMPANIES, workers=2, region=MU, **options)
        return result, json.loads(store.read(board.BOARD_KEY))

    def test_local_and_remote_roles_are_told_apart(self):
        result, data = self.build({
            "local": [
                role("Ebene", "Senior Software Engineer"),
                role("Ebene", "Accountant"),
                role("London, United Kingdom", "Software Engineer"),
            ],
            "far": [
                role("Home based - Worldwide", "Backend Engineer"),
                role("Home based - EMEA", "Platform Engineer", description="Pay Rs 90,000 a month (India)"),
                role("Remote - Worldwide", "Account Manager"),
            ],
        }, estimate_pay=True)

        self.assertEqual((result.roles, result.skipped, result.not_engineering, result.local_not_engineering), (3, 1, 2, 1))
        self.assertEqual(data["region"], "mu")
        rows = {row["job_title"]: row for row in data["listings"]}
        local = rows["Senior Software Engineer"]
        self.assertEqual((local["open_to"], local["region"]), ("local", "Ebene, Mauritius"))
        self.assertEqual((local["salary"], local["salary_estimated"]), ("Rs 80k – Rs 150k", True))
        for title in ("Backend Engineer", "Platform Engineer"):
            self.assertEqual((rows[title]["open_to"], rows[title]["arrangement"]), ("remote", "Remote"))
            self.assertEqual((rows[title]["salary"], rows[title]["salary_estimated"]), ("", False))
        # a remote-only employer with nothing open is left off
        self.assertEqual([c["id"] for c in data["companies"]], ["local-co", "far-co"])

    def test_pay_is_not_estimated_unless_asked(self):
        _, data = self.build({"local": [
            role("Ebene", "Senior Software Engineer"),
            role("Ebene", "Software Engineer", description="Salary: Rs 60,000 per month"),
        ]})
        self.assertEqual(
            {row["job_title"]: (row["salary"], row["salary_estimated"]) for row in data["listings"]},
            {"Senior Software Engineer": ("", False), "Software Engineer": ("Rs 60k", False)},
        )

    def test_an_estimate_from_an_earlier_sync_is_dropped(self):
        store = DirStore(tempfile.mkdtemp())
        store.write("static/logos/local-co.png", b"png", "image/png", "")
        companies = self.COMPANIES[:1]
        found = [role("Ebene", "Senior Software Engineer")]
        with mock.patch.object(board, "fetch", return_value=found):
            board.build(store, companies, region=MU, estimate_pay=True)
        with mock.patch.object(board, "fetch", side_effect=SourceError("down")):
            board.build(store, companies, region=MU)
        (row,) = json.loads(store.read(board.BOARD_KEY))["listings"]
        self.assertEqual((row["salary"], row["salary_estimated"]), ("", False))

    def test_a_hiring_company_must_be_named_when_the_list_asks(self):
        companies = [{**self.COMPANIES[0], "hiring_entity": "Local Tech Ltd"}]
        store = DirStore(tempfile.mkdtemp())
        store.write("static/logos/local-co.png", b"png", "image/png", "")
        found = [
            role("Ebene", "Software Engineer", description="Local Tech\u00a0Ltd is hiring."),
            role("Ebene", "Network Administrator", description="The group is hiring."),
        ]
        with mock.patch.object(board, "fetch", return_value=found):
            board.build(store, companies, region=MU)
        rows = json.loads(store.read(board.BOARD_KEY))["listings"]
        self.assertEqual([row["job_title"] for row in rows], ["Software Engineer"])

    def test_a_role_listed_without_its_text_keeps_the_last_text(self):
        companies = [self.COMPANIES[0]]
        store = DirStore(tempfile.mkdtemp())
        store.write("static/logos/local-co.png", b"png", "image/png", "")
        rows = []
        for text in ("Build things.", ""):
            with mock.patch.object(board, "fetch", return_value=[role("Ebene", "Software Engineer", description=text)]):
                board.build(store, companies, region=MU)
            rows += json.loads(store.read(board.BOARD_KEY))["listings"]
        self.assertEqual(rows[0]["description"], "Build things.")
        self.assertEqual(rows[1]["description_digest"], rows[0]["description_digest"])
        self.assertEqual(rows[1]["description"], "Build things.")

    def test_a_role_listed_without_its_text_keeps_posted_pay_only_for_the_same_job(self):
        for later, pay, text in (
            ("Java Developer", "Rs 60k – Rs 80k", "Pay: MUR 60,000 - 80,000 per month."),
            ("Network Engineer", "", ""),
        ):
            store = DirStore(tempfile.mkdtemp())
            store.write("static/logos/local-co.png", b"png", "image/png", "")
            first = role("Ebene", "Java Developer", description="Pay: MUR 60,000 - 80,000 per month.")
            for found in (first, replace(first, title=later, description="")):
                with mock.patch.object(board, "fetch", return_value=[found]):
                    board.build(store, self.COMPANIES[:1], region=MU)
            (row,) = json.loads(store.read(board.BOARD_KEY))["listings"]
            with self.subTest(later=later):
                self.assertEqual((row["salary"], row["description"]), (pay, text))
                self.assertFalse(row["salary_estimated"])

    def test_a_remote_job_listed_twice_is_shown_once(self):
        result, data = self.build({
            "local": [role("Ebene", "Software Engineer"), role("Moka", "Software Engineer", country="MU")],
            "far": [
                role("Home based - EMEA", "Backend Engineer", posted_at=datetime(2026, 1, 1, tzinfo=timezone.utc)),
                role("Home based - Worldwide", "Backend  Engineer"),
            ],
        })
        rows = [(row["open_to"], row["region"]) for row in data["listings"]]
        self.assertEqual(result.roles, 3)
        self.assertEqual([r for r in rows if r[0] == "remote"], [("remote", "Home based - Worldwide")])

    def test_frci_and_esokia_pages(self):
        frci = """<div class="joblisting-acc-repeat"><div class="joblisting-acc-head" id="software-engineer">
            <div class="joblisting-acc-head-title">Software Engineer </div></div>
            <div class="joblisting-acc-body"><p>Description.</p><p>Build.</p><strong>Location:</strong> Phoenix</div></div>"""
        with mock.patch.object(sources, "get_text", return_value=frci):
            (found,) = sources.fetch("frci", "www.frci.net", MU)
        self.assertEqual((found.title, found.location, classify.mauritius(found)), ("Software Engineer", "Phoenix", "local"))
        self.assertTrue(found.url.endswith("/en/join-our-team#software-engineer"))
        listing = '<a href="/fr/carriere/dev">x</a><a href="/fr/carriere/other">y</a>'

        def page(place):
            return (f'<h1 class="CareerSub_career-title__a heading-1">Développeur</h1>'
                    f'<div class="CareerSub_location__b"><svg></svg>{place}</div>'
                    f'<div class="CareerSub_rich-text__c"><p>Coder.</p></div>')

        replies = [listing, page("Maurice"), page("Madagascar")]
        with mock.patch.object(sources, "get_text", side_effect=replies), mock.patch.object(sources.time, "sleep"):
            here, there = sources.fetch("esokia", "esokia.com", MU)
        self.assertEqual((here.country, here.location, here.description), ("MU", "Mauritius", "Coder."))
        self.assertEqual((classify.mauritius(there), there.location), ("", "Madagascar"))

    def test_a_manager_in_mauritius_shows_no_pay(self):
        _, data = self.build({"local": [role("Ebene", "Engineering Manager")]})
        (row,) = data["listings"]
        self.assertEqual((row["salary"], row["salary_estimated"]), ("", False))

    def test_the_mauritius_office_is_listed_first(self):
        entry = board.listing_entry(role("Malaga, Spain; Ebene, Mauritius"), "x", "2026-12-30", MU, "local")
        self.assertEqual(entry["region"], "Ebene, Mauritius")

    def test_the_uk_board_has_no_open_to_field(self):
        entry = board.listing_entry(role("London"), "x", "2026-12-30")
        self.assertNotIn("open_to", entry)


class CompanyListTests(unittest.TestCase):
    def test_every_company_fact_names_its_source(self):
        for company in board.load_companies(board.MU_COMPANIES_FILE):
            if company.get("hiring_entity"):
                self.assertTrue(company["sources"]["hiring_entity"].startswith("https://"), company["name"])
            for fact in ("description", "location", "stage"):
                source = company.get("sources", {}).get(fact, "")
                self.assertEqual(bool(company[fact]), source.startswith("https://"), f"{company['name']}: {fact}")

    def test_the_lists_load_and_refused_systems_are_left_out(self):
        companies = board.load_region_companies(MU)
        self.assertEqual(len({c["name"] for c in companies}), len(companies))
        for company in companies:
            self.assertNotEqual(company["ats"], "smartrecruiters", company["name"])
            self.assertIn(company["industry"], {
                "it-services", "fintech", "software-and-infrastructure", "telecoms", "ai", "consumer",
                "health-and-life-sciences", "climate-and-energy"}, company["name"])
            self.assertTrue(company["ats"] == "link" or company["ats"] in sources.FETCHERS, company["name"])
        self.assertEqual(board.load_region_companies(UK), board.load_companies())


if __name__ == "__main__":
    unittest.main()
