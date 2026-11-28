"""Regression cases for the synthetic checkout price verifier."""

import unittest

from dripcheck_local import CASES, fixture_pages, verify


class PriceVerifierTests(unittest.TestCase):
    def test_deposit_label_needs_review_even_when_the_amounts_match(self):
        corrected = CASES[1]
        listing, review = fixture_pages(corrected, "reference")
        cases = (
            (listing.replace("Advertised total", "Refundable deposit"), review),
            (listing, review.replace("Amount due", "Deposit due")),
        )
        for changed_listing, changed_review in cases:
            with self.subTest(listing=changed_listing != listing):
                verdict, _ = verify(changed_listing, changed_review, corrected.name, "reference", 0)
                self.assertEqual(verdict, "Needs review")

    def test_visible_price_label_survives_changed_markup(self):
        broken = CASES[0]
        listing, review = fixture_pages(broken, "reference")
        changed_listing = listing.replace('data-field="quote"', 'data-price="quote"')
        verdict, _ = verify(changed_listing, review, broken.name, "reference", 0)
        self.assertEqual(verdict, "Flag")

    def test_changed_base_price_and_fee_are_reconciled(self):
        broken = CASES[0]
        listing, review = fixture_pages(broken, "reference")
        listing = listing.replace("£40.00", "£52.00")
        review = review.replace("£43.00", "£56.00").replace("£3.00", "£4.00")
        for upfront, expected in (("£52.00", "Flag"), ("£56.00", "Clear"), ("£54.00", "Needs review")):
            with self.subTest(upfront=upfront):
                observed, _ = verify(listing.replace("£52.00", upfront), review, broken.name, "reference", 0)
                self.assertEqual(observed, expected)

    def test_evidence_requires_unique_label_and_unambiguous_mandatory_fee(self):
        corrected = CASES[1]
        listing, review = fixture_pages(corrected, "reference")
        cases = (
            (listing, review.replace("</dl>", "<dt>Amount due</dt><dd>£43.00</dd></dl>")),
            (listing, review.replace("Mandatory booking fee", "Not a mandatory booking fee")),
            (listing, review.replace("£3.00", "£50.00")),
            (listing, review.replace("£3.00", "£0.00")),
        )
        for changed_listing, changed_review in cases:
            with self.subTest(review=changed_review):
                observed, _ = verify(changed_listing, changed_review, corrected.name, "reference", 0)
                self.assertEqual(observed, "Needs review")


if __name__ == "__main__":
    unittest.main()
