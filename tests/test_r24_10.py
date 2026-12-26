"""Reference verification against synthetic text and simulated HTTPS responses."""
from email.message import Message
from io import BytesIO
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch
from urllib.error import HTTPError

import desk_insights
import web_tools as web


class MultiSentenceTests(unittest.TestCase):
    def test_correction_outside_exact_quote(self):
        for claim, correction, reason in (
            ("신청 가능한 인원은 150명입니다.", "신청 가능한 인원은 50명입니다.", "numbers"),
            ("이 제품의 가격은 32만원입니다.", "이 제품의 가격은 32원입니다.", "units"),
            ("참가비 32만원.", "참가비 32원.", "units"),
            ("한국어를 지원합니다.", "한국어를 지원하지 않습니다.", "negation"),
        ):
            quote = "행사 참가 안내입니다. " + claim
            for body in (quote + " " + correction, correction + "\n" + quote,
                         "📌 안내입니다. " + (quote + " ") * 3 + correction):
                with self.subTest(body=body):
                    result = web.compare_source(quote, body)
                    self.assertEqual((result["status"], result["reason"]), ("insufficient", "mixed"))
                    first, second = result["passages"][:2]
                    for row, text, key in ((first, quote, "same_text"), (second, correction, reason)):
                        self.assertEqual(body[row["start"]:row["end"]], text)
                        self.assertEqual((row["text"], row["reason"]), (text, key))

    def test_corrections_to_separate_claims_keep_original_offsets(self):
        quote = "신청 가능한 인원은 150명입니다. 행사 참가 안내입니다. 참가 비용은 32만원입니다."
        before = "참가 비용은 32원입니다."
        after = "신청 가능한 인원은 50명입니다."
        body = before + "\r\n " + quote + " " + after
        result = web.compare_source(quote, body)
        self.assertEqual(result["reason"], "mixed")
        self.assertEqual({p["reason"]: body[p["start"]:p["end"]] for p in result["passages"]},
                         {"same_text": quote, "numbers": after, "units": before})

    def test_exact_repeats_and_unrelated_numbers_are_not_corrections(self):
        quote = "신청 가능한 인원은 150명입니다. 신청 가능한 인원은 50명입니다."
        body = quote + " " + quote + " 오늘 부산의 기온은 10도입니다."
        self.assertEqual(web.compare_source(quote, body)["status"], "matched")


class ApprovedReferenceTests(unittest.TestCase):
    def setUp(self):
        self.url = "https://example.org/source"
        self.req = dict(approved=True, thread=1, turn=2, reference=0, url=self.url)
        self.excerpt = "행사 참가 안내입니다. 신청 가능한 인원은 150명입니다."
        root = self.enterContext(TemporaryDirectory())
        self.desk = SimpleNamespace(db=Mock(), integrations=SimpleNamespace(root=root), cancel=None)
        self.desk.db.history.return_value = [
            dict(id=2, details=dict(references=[dict(url=self.url, excerpt=self.excerpt)]))]
        self.resolve = self.enterContext(patch.object(web, "_address", return_value="8.8.8.8"))
        self.open = self.enterContext(patch.object(web, "build_opener")).return_value.open
        self.crawl = self.enterContext(patch.object(web, "_crawl", return_value=self.excerpt))

    def redirect(self, location, code=302):
        return HTTPError(self.url, code, "redirect", {"Location": location}, None)

    def page(self):
        response = BytesIO(b"<html></html>")
        response.headers = Message()
        response.headers["Content-Type"] = "text/html"
        response.status = 200
        return response

    def test_other_domain_stops_before_dns_and_does_not_disclose_query(self):
        for code in (301, 302, 303, 307, 308):
            with self.subTest(code=code):
                self.resolve.reset_mock()
                self.open.reset_mock()
                self.open.side_effect = [self.redirect("//other.example/private?key=secret", code), self.page()]
                with self.assertRaisesRegex(ValueError, "주소.*다시 확인") as error:
                    desk_insights.verify_reference(self.desk, self.req)
                self.assertNotIn("secret", str(error.exception))
                self.assertNotIn("private", str(error.exception))
                self.resolve.assert_called_once_with("example.org")
                self.assertEqual(self.open.call_count, 1)
                self.crawl.assert_not_called()

    def test_same_host_redirect_cannot_then_change_to_subdomain(self):
        self.open.side_effect = [self.redirect("/next"), self.redirect("https://sub.example.org/")]
        with self.assertRaisesRegex(ValueError, "다른 도메인"):
            desk_insights.verify_reference(self.desk, self.req)
        self.assertEqual(self.resolve.call_args_list, [call("example.org"), call("example.org")])
        self.assertEqual(self.open.call_count, 2)
        self.crawl.assert_not_called()

    def test_invalid_redirect_does_not_expose_credentials_or_leak_restriction(self):
        self.open.side_effect = [self.redirect("https://user:secret@other.example/path")]
        with self.assertRaises(ValueError) as error:
            desk_insights.verify_reference(self.desk, self.req)
        self.assertNotIn("secret", str(error.exception))
        self.resolve.assert_called_once_with("example.org")
        self.open.side_effect = [self.redirect("https://other.example/path"), self.page()]
        result = web.read(self.url, "crawl4ai", self.desk.integrations.root)
        self.assertEqual(result["url"], "https://other.example/path")

    def test_same_host_normalized_redirect_preserves_comparison(self):
        self.open.side_effect = [self.redirect("https://EXAMPLE.ORG:443/next"), self.page()]
        self.crawl.return_value = self.excerpt + " 신청 가능한 인원은 50명입니다."
        result = desk_insights.verify_reference(self.desk, self.req)
        self.assertEqual(result["final_url"], "https://example.org/next")
        self.assertEqual(result["comparison"]["reason"], "mixed")
        self.assertEqual([c.args[0].full_url for c in self.open.call_args_list],
                         [self.url, result["final_url"]])


if __name__ == "__main__":
    unittest.main()
