import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

from jobapi import lambda_handler, validation
from jobapi.devserver import build_server

from .test_app import CLAIMS, PREFERENCES, Browser, FakeTable, make_app

SITE = "http://localhost:3001"
MU = {**PREFERENCES, "places": ["ebene", "plaines-wilhems", "remote"], "stages": ["private"], "minSalary": 60}


class ValidationTest(unittest.TestCase):
    def test_mauritius_places_and_private_stage(self):
        self.assertEqual(validation.preferences(MU, "mu")["places"], MU["places"])
        self.assertEqual(validation.preferences(MU, "mu")["stages"], ["private"])
        with self.assertRaises(validation.Invalid):
            validation.preferences(PREFERENCES, "mu")  # London is not a Mauritian place

    def test_uk_still_refuses_them(self):
        for field, value in (("places", ["ebene"]), ("stages", ["private"])):
            with self.assertRaises(validation.Invalid):
                validation.preferences({**PREFERENCES, field: value})


class DevServerTest(unittest.TestCase):
    def serve(self, *flags):
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        server = build_server(["--port", "0", "--data", data.name, "--site-origin", SITE, *flags])
        self.assertEqual(server.server_address[0], "127.0.0.1")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_port
        self.cookies = {}

    def send(self, method, path, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(connection.close)
        headers = {"Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items())}
        if method != "GET":
            headers.update({"Origin": SITE, "X-CSRFToken": self.cookies.get("csrftoken", "")})
        connection.request(method, path, json.dumps(body) if body is not None else None, headers)
        response = connection.getresponse()
        for name, value in response.getheaders():
            if name == "Set-Cookie":
                key, _, rest = value.partition("=")
                self.cookies[key] = rest.split(";")[0]
        return response.status, json.loads(response.read())

    def test_test_account_signs_in_and_saves_mauritius_answers(self):
        self.serve("--region", "mu", "--accept-test-credentials")
        self.assertIs(self.send("GET", "/api/auth/config/")[1]["test_credentials"], True)
        status, me = self.send("POST", "/api/auth/google/", {"credential": "test:local:local@example.com"})
        self.assertEqual((status, me["user"]["email"]), (200, "local@example.com"))
        status, me = self.send("PUT", "/api/me/", {"preferences": MU})
        self.assertEqual((status, me["preferences"]["places"]), (200, MU["places"]))

    def test_without_the_flag(self):
        self.serve()
        self.assertNotIn("test_credentials", self.send("GET", "/api/auth/config/")[1])
        status, _ = self.send("POST", "/api/auth/google/", {"credential": "test:local:local@example.com"})
        self.assertEqual(status, 401)

    def test_agent_without_the_package_answers_503(self):
        self.serve("--region", "mu")
        self.send("GET", "/api/auth/config/")
        with mock.patch.dict(sys.modules, {"anthropic": None}):
            status, reply = self.send("POST", "/api/agent/", {"messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual((status, reply["error"]), (503, "the assistant is not set up here"))


class EditionsShareOneLambdaTest(unittest.TestCase):
    UK = "https://uk.example.com"
    MU = "https://mu.example.com"

    def setUp(self):
        self.table = FakeTable()
        ssm = mock.Mock()
        ssm.get_parameter.return_value = {"Parameter": {"Value": "s" * 40}}
        boto3 = mock.Mock()
        boto3.client.return_value = ssm
        boto3.resource.return_value.Table.return_value = self.table
        env = {
            "SESSION_SECRET_PARAM": "a", "ORIGIN_SECRET_PARAM": "b", "GOOGLE_CLIENT_ID": "id",
            "SITE_ORIGIN": self.UK, "SITE_ORIGIN_MU": self.MU, "USERS_TABLE": "users",
        }
        lambda_handler._app.cache_clear()
        self.addCleanup(lambda_handler._app.cache_clear)
        for patch in (mock.patch.dict(sys.modules, {"boto3": boto3}), mock.patch.dict(os.environ, env)):
            patch.start()
            self.addCleanup(patch.stop)
        for region in ("uk", "mu"):
            lambda_handler._app(region).verify_google = lambda credential, client_id: CLAIMS

    def call(self, region, method, path, origin, body=None, cookies=()):
        headers = {"X-Origin-Verify": "s" * 40, "X-CSRFToken": "t", "Origin": origin}
        if region:
            headers["X-Site-Region"] = region
        return lambda_handler.handler({
            "rawPath": path, "requestContext": {"http": {"method": method}}, "headers": headers,
            "cookies": ["csrftoken=t", *cookies], "body": json.dumps(body or {}),
        }, None)

    def sign_in(self, region, origin):
        result = self.call(region, "POST", "/api/auth/google/", origin, {"credential": "x"})
        self.assertEqual(result["statusCode"], 200, result["body"])
        return [c.split(";")[0] for c in result["cookies"] if c.startswith("session=")]

    def test_the_same_person_has_separate_accounts(self):
        uk, mu = self.sign_in(None, self.UK), self.sign_in("mu", self.MU)
        self.assertEqual(self.call(None, "PUT", "/api/me/", self.UK, {"preferences": PREFERENCES}, uk)["statusCode"], 200)
        self.assertEqual(self.call("mu", "PUT", "/api/me/", self.MU, {"preferences": MU}, mu)["statusCode"], 200)
        self.assertEqual(set(self.table.items), {CLAIMS["sub"], "mu#" + CLAIMS["sub"]})
        me = json.loads(self.call(None, "GET", "/api/me/", self.UK, cookies=uk)["body"])
        self.assertEqual(me["preferences"]["places"], PREFERENCES["places"])
        me = json.loads(self.call("mu", "GET", "/api/me/", self.MU, cookies=mu)["body"])
        self.assertEqual(me["preferences"]["places"], MU["places"])
        self.assertEqual(self.call("mu", "DELETE", "/api/me/", self.MU, cookies=mu)["statusCode"], 200)
        self.assertEqual(set(self.table.items), {CLAIMS["sub"]})

    def test_each_edition_accepts_only_its_own_origin(self):
        for region, origin in (("mu", self.UK), ("uk", self.MU), (None, self.MU), ("fr", self.MU)):
            result = self.call(region, "POST", "/api/auth/google/", origin, {"credential": "x"})
            self.assertEqual(result["statusCode"], 403, (region, origin))


class LambdaNeverAcceptsTestCredentialsTest(unittest.TestCase):
    def test_no_flag_and_no_test_sign_in(self):
        ssm = mock.Mock()
        ssm.get_parameter.return_value = {"Parameter": {"Value": "s" * 40}}
        boto3 = mock.Mock()
        boto3.client.return_value = ssm
        env = {
            "SESSION_SECRET_PARAM": "a", "ORIGIN_SECRET_PARAM": "b", "GOOGLE_CLIENT_ID": "id",
            "SITE_ORIGIN": "https://uk.example.com", "SITE_ORIGIN_MU": SITE, "USERS_TABLE": "users",
            "ACCEPT_TEST_CREDENTIALS": "1",
        }
        lambda_handler._app.cache_clear()
        self.addCleanup(lambda_handler._app.cache_clear)
        with mock.patch.dict(sys.modules, {"boto3": boto3}), mock.patch.dict(os.environ, env):
            app = lambda_handler._app("mu")
        self.assertEqual(app.config.region, "mu")
        self.assertFalse(app.config.test_credentials)
        browser = Browser(app, origin=SITE, origin_secret="s" * 40)
        self.assertEqual(browser.send("GET", "/api/auth/config/").body, {"google_client_id": "id"})
        response = browser.send("POST", "/api/auth/google/", {"credential": "test:local:local@example.com"})
        self.assertEqual(response.status, 401)

    def test_the_default_app_never_offers_it(self):
        body = Browser(make_app()).send("GET", "/api/auth/config/").body
        self.assertNotIn("test_credentials", body)


if __name__ == "__main__":
    unittest.main()
