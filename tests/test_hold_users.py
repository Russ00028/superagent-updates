import unittest
from unittest.mock import patch

import wd_agent


class HoldUsersTests(unittest.TestCase):
    def test_date_formats_and_validation(self):
        for value in ("2027-01-02", "02-01-2027", "02/01/2027", "02 Jan 2027", "2 January 2027"):
            self.assertEqual(wd_agent._clean_hold_user_date(value), "2027-01-02", value)
        self.assertEqual(wd_agent._format_hold_user_date("2027-01-02"), "02 Jan 2027")
        for value in ("", "not a date", "31 Feb 2027", "2027-13-01", "02 Foo 2027"):
            self.assertEqual(wd_agent._clean_hold_user_date(value), "", value)

    def test_clean_user_dates_filters_and_keeps_exact_names(self):
        dates = {"Alice": "02/01/2027", "alice": "bad", "Bob": "03 Jan 2027"}
        self.assertEqual(
            wd_agent._clean_user_dates(dates, {"Alice": "reason"}),
            {"Alice": "2027-01-02"},
        )
        self.assertEqual(wd_agent._clean_user_dates("bad"), {})

    def test_reason_allows_120_characters(self):
        reason = "x" * 130
        self.assertEqual(wd_agent._clean_user_reasons({"alice": reason}), {"alice": "x" * 120})

    def test_update_site_config_stores_dates_for_reasons(self):
        cfg = {"enabled": False, "hold_user_reasons": {}, "hold_user_dates": {}}
        with patch.object(wd_agent, "site_cfg", return_value=cfg), \
                patch.object(wd_agent, "save_config"), \
                patch.object(wd_agent, "is_site_enabled", return_value=False):
            wd_agent.update_site_config(
                "mystic",
                hold_user_reasons={"alice": "MAINTENANCE", "bob": "CHECK"},
                hold_user_dates={"alice": "02 Jan 2027", "bob": "bad", "carol": "03 Jan 2027"},
            )
        self.assertEqual(cfg["hold_user_reasons"], {"alice": "MAINTENANCE", "bob": "CHECK"})
        self.assertEqual(cfg["hold_user_dates"], {"alice": "2027-01-02"})

    def test_teams_message_has_reason_date_and_tag(self):
        users = {"alice": "x" * 120}
        dates = {"alice": "2027-01-02"}
        with patch.object(wd_agent, "site_cfg", return_value={
            "hold_user_reasons": users,
            "hold_user_dates": dates,
        }):
            msg = wd_agent._obscure_note_message("mystic:1234567890", "alice")
        self.assertEqual(
            msg,
            "ticket id : 1234567890\n"
            "user alice\n"
            "HELP CHECK THIS " + ("X" * 120) + " IF CAN WD\n"
            "date : 02 Jan 2027 #7890",
        )
        self.assertIsNotNone(wd_agent._HELP_FORMAT_RE.search(msg))

    def test_legacy_hold_user_without_date_keeps_old_layout(self):
        with patch.object(wd_agent, "site_cfg", return_value={
            "hold_user_reasons": {"alice": "MAINTENANCE"},
            "hold_user_dates": {},
        }):
            msg = wd_agent._obscure_note_message("mystic:1234567890", "alice")
        self.assertEqual(
            msg,
            "ticket id : 1234567890\n"
            "user alice\n"
            "HELP CHECK THIS MAINTENANCE IF CAN WD #7890",
        )


if __name__ == "__main__":
    unittest.main()
