"""Market and sponsorship rules: odd location strings and phrase lists."""

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from job_filters import SkillResult, check_job, classify_market, skills_score, sponsorship_verdict  # noqa: E402
from job_key import make_key  # noqa: E402
from search_settings import load_settings  # noqa: E402

S = load_settings(ROOT / "search.example.yml")


class MarketTests(unittest.TestCase):
    def test_odd_india_strings(self):
        for loc in ["Bengaluru, Karnataka, IN", "Bangalore Urban", "Remote (India)",
                    "BLR", "Remote - India", "Remote – India", "Work from home, India",
                    "BENGALURU"]:
            self.assertEqual(classify_market(loc, S), "india", loc)

    def test_odd_abroad_strings(self):
        for loc in ["Dubai - UAE", "Ho Chi Minh City, Viet Nam", "東京都", "London, UK",
                    "Remote - Singapore", "Riyadh, KSA", "Prague, Czech Republic",
                    "Düsseldorf, Deutschland", "Tokyo"]:
            self.assertEqual(classify_market(loc, S), "abroad", loc)

    def test_india_wins_when_both_match(self):
        self.assertEqual(classify_market("Bengaluru or Singapore", S), "india")

    def test_india_alone_with_another_city_is_other(self):
        for loc in ["Mumbai, India", "Pune, IN", "Delhi, India"]:
            self.assertEqual(classify_market(loc, S), "other", loc)

    def test_remote_marker_with_india_is_india(self):
        for loc in ["Remote, Mumbai, India", "Anywhere in India", "WFH - India"]:
            self.assertEqual(classify_market(loc, S), "india", loc)

    def test_blank_location_is_unknown(self):
        for loc in ["", "   ", None, "\n\t"]:
            self.assertEqual(classify_market(loc, S), "unknown", repr(loc))

    def test_remote_apac_is_other(self):
        self.assertEqual(classify_market("Remote - APAC", S), "other")

    def test_short_aliases_do_not_match_inside_words(self):
        for loc in ["Milwaukee, WI", "Sukuk Desk", "Bukit, Malaysia"]:
            self.assertEqual(classify_market(loc, S), "other", loc)

    def test_names_inside_other_words_do_not_match(self):
        self.assertEqual(classify_market("Romania", S), "abroad")
        self.assertEqual(classify_market("Indiana, USA", S), "other")
        self.assertEqual(classify_market("Remote - Indiana", S), "other")
        self.assertEqual(classify_market("Bangalored", S), "other")

    def test_variant_spellings_of_target_places(self):
        for loc in ["München", "Zürich", "Manchester, GB", "Edinburgh, Scotland", "Prague",
                    "Lisboa", "Warszawa", "Kraków", "Saigon", "HCMC", "Jeddah",
                    "Ho Chi Minh City"]:
            self.assertEqual(classify_market(loc, S), "abroad", loc)

    def test_bare_in_token_needs_remote_marker(self):
        self.assertEqual(classify_market("Remote, IN", S), "india")
        self.assertEqual(classify_market("Remote (IN)", S), "india")
        for loc in ["Chicago, IN", "IN-46201", "Indianapolis, IN", "Remote in Berlin",
                    "Remote, Chicago, IN"]:
            self.assertNotEqual(classify_market(loc, S), "india", loc)
        self.assertEqual(classify_market("Chicago, IN", S), "other")

    def test_bare_india_is_unknown(self):
        for loc in ["India", " india. ", "India,"]:
            self.assertEqual(classify_market(loc, S), "unknown", loc)
        self.assertEqual(classify_market("Mumbai, India", S), "other")

    def test_pan_india_and_state_only_strings_are_unknown(self):
        for loc in ["Pan India", "PAN India", "Pan-India", "Karnataka, India", "Maharashtra, India"]:
            self.assertEqual(classify_market(loc, S), "unknown", loc)
        self.assertEqual(classify_market("Bengaluru, Karnataka, India", S), "india")
        self.assertEqual(classify_market("Remote - APAC", S), "other")
        self.assertEqual(classify_market("Chicago, IN", S), "other")

    def test_new_england_and_new_south_wales_are_not_uk(self):
        self.assertEqual(classify_market("Boston, New England", S), "other")
        self.assertEqual(classify_market("Sydney, New South Wales", S), "other")
        self.assertEqual(classify_market("Cardiff, Wales", S), "abroad")
        self.assertEqual(classify_market("Leeds, England", S), "abroad")

    def test_multi_location_best_market_wins(self):
        self.assertEqual(classify_market("Remote, US; Remote, IN", S), "india")
        self.assertEqual(classify_market("Berlin | Paris", S), "abroad")
        self.assertEqual(classify_market("Austin / Berlin", S), "abroad")
        self.assertEqual(classify_market("Austin; Denver", S), "other")
        self.assertEqual(classify_market("Austin;\nBengaluru", S), "india")
        self.assertEqual(classify_market("Bengaluru or Singapore", S), "india")
        self.assertEqual(classify_market("Remote/Hybrid, Austin", S), "other")

    def test_split_keeps_remote_marker_with_its_country(self):
        for loc in ["Remote / IN", "Remote | IN", "Remote / India", "Remote | India",
                    "Remote; India", "Remote\nIndia", "India / Remote", "WFH | India"]:
            self.assertEqual(classify_market(loc, S), "india", repr(loc))

    def test_only_separators_is_unknown(self):
        for loc in ["; ;", " | ", " / ", ";\n;"]:
            self.assertEqual(classify_market(loc, S), "unknown", repr(loc))

    def test_unrelated_location_is_other(self):
        self.assertEqual(classify_market("Austin, Texas", S), "other")


class SponsorshipTests(unittest.TestCase):
    def test_refusal_wins_over_stated_phrase(self):
        self.assertEqual(sponsorship_verdict("We offer no visa sponsorship for this role."), "refused")
        self.assertEqual(
            sponsorship_verdict("Visa sponsorship is great, but we do not sponsor."), "refused")

    def test_every_refusal_phrase(self):
        for p in ["no visa sponsorship", "not able to sponsor", "unable to sponsor",
                  "cannot sponsor", "can't sponsor", "will not sponsor", "won't sponsor",
                  "does not sponsor", "do not sponsor", "without sponsorship",
                  "sponsorship is not available", "sponsorship not available",
                  "must have the right to work", "must already have the right to work",
                  "must be authorized to work", "must be authorised to work",
                  "no relocation"]:
            self.assertEqual(sponsorship_verdict(f"Note: {p.upper()}."), "refused", p)

    def test_every_stated_phrase(self):
        for p in ["visa sponsorship", "will sponsor", "sponsorship available",
                  "sponsorship provided", "relocation support", "relocation assistance",
                  "relocation package", "employment pass", "eu blue card",
                  "skilled worker visa", "work permit support"]:
            self.assertEqual(sponsorship_verdict(f"We offer {p} to the right person."), "stated", p)

    def test_curly_apostrophes(self):
        self.assertEqual(sponsorship_verdict("Sorry, we can’t sponsor."), "refused")
        self.assertEqual(sponsorship_verdict("We won’t sponsor visas."), "refused")

    def test_negated_stated_phrases_are_refused(self):
        for d in ["We do not offer visa sponsorship.",
                  "We are unable to provide visa sponsorship.",
                  "This role is not eligible for visa sponsorship.",
                  "We cannot provide visa sponsorship for this position",
                  "Visa sponsorship: No",
                  "Visa sponsorship - no.",
                  "Visa sponsorship: No\nRelocation: yes",
                  "We do not provide relocation assistance.",
                  "Relocation assistance is not available.",
                  "We don\u2019t offer visa sponsorship.",
                  "We will not be able to offer visa sponsorship.",
                  "We don't sponsor visas.", "She doesn\u2019t sponsor"]:
            self.assertEqual(sponsorship_verdict(d), "refused", d)

    def test_form_style_refusals(self):
        for d in ["Visa sponsorship: No (EU citizens only)", "Visa sponsorship: No - EU only",
                  "Visa sponsorship: No / Relocation: No", "Visa sponsorship \u2013 no",
                  "Visa sponsorship \u2014 no", "Visa sponsorship: not provided",
                  "Visa sponsorship: Not offered", "Visa sponsorship: unavailable",
                  "Relocation assistance: not available", "Visa sponsorship: none",
                  "Visa sponsorship: n/a", "Visa sponsorship: No"]:
            self.assertEqual(sponsorship_verdict(d), "refused", d)

    def test_contraction_negations(self):
        for d in ["We aren't offering visa sponsorship", "Visa sponsorship isn\u2019t offered",
                  "We are not currently offering visa sponsorship"]:
            self.assertEqual(sponsorship_verdict(d), "refused", d)

    def test_no_relocation_does_not_override_offered_sponsorship(self):
        self.assertEqual(
            sponsorship_verdict("No relocation needed; we offer visa sponsorship"), "stated")
        self.assertEqual(sponsorship_verdict("No relocation."), "refused")
        self.assertEqual(sponsorship_verdict("No relocation. No visa sponsorship."), "refused")

    def test_negated_relocation_is_weak(self):
        self.assertEqual(sponsorship_verdict(
            "Relocation support - not provided but visa sponsorship available"), "stated")
        self.assertEqual(sponsorship_verdict("We do not provide relocation assistance."), "refused")
        self.assertEqual(sponsorship_verdict("No relocation assistance."), "refused")
        self.assertEqual(sponsorship_verdict("Relocation support - not provided"), "refused")
        self.assertEqual(sponsorship_verdict(
            "No relocation assistance. No visa sponsorship."), "refused")

    def test_not_yet_style_negations_are_refused(self):
        for d in ["We do not yet offer visa sponsorship",
                  "We don't yet provide visa sponsorship.",
                  "We are not yet able to offer visa sponsorship",
                  "We are not however offering visa sponsorship",
                  "We do not though offer visa sponsorship"]:
            self.assertEqual(sponsorship_verdict(d), "refused", d)

    def test_hyphen_inside_a_word_is_not_a_refusal(self):
        self.assertEqual(sponsorship_verdict("Visa sponsorship: no-cost relocation"), "stated")
        self.assertEqual(sponsorship_verdict("Visa sponsorship: No - EU only"), "refused")

    def test_plain_stated_stays_stated(self):
        self.assertEqual(
            sponsorship_verdict("We offer visa sponsorship and relocation support."), "stated")
        self.assertEqual(sponsorship_verdict("Visa sponsorship: yes"), "stated")
        self.assertEqual(sponsorship_verdict("Visa sponsorship: no restrictions apply"), "stated")
        self.assertEqual(sponsorship_verdict("Not only visa sponsorship but a bonus"), "stated")

    def test_comma_or_sentence_end_stops_the_negation(self):
        # Documented choice: "No problem" is a separate clause, so the offer stands.
        self.assertEqual(sponsorship_verdict("No problem, we provide visa sponsorship"), "stated")
        self.assertEqual(sponsorship_verdict("Not a startup. We provide visa sponsorship."),
                         "stated")

    def test_phrase_words_joined_by_hyphen_or_colon(self):
        self.assertEqual(sponsorship_verdict("Sponsorship: not available"), "refused")
        self.assertEqual(sponsorship_verdict("You must have the right-to-work in the UK"),
                         "refused")
        self.assertEqual(sponsorship_verdict("Visa-sponsorship offered"), "stated")

    def test_relocation_package_is_stated(self):
        self.assertEqual(sponsorship_verdict("Includes a relocation package."), "stated")

    def test_none_and_empty_are_not_stated(self):
        self.assertEqual(sponsorship_verdict(None), "not_stated")
        self.assertEqual(sponsorship_verdict(""), "not_stated")

    def test_plain_description_is_not_stated(self):
        self.assertEqual(sponsorship_verdict("Build dashboards in SQL."), "not_stated")


class SkillsScoreTests(unittest.TestCase):
    CORE = ("Power BI", "DAX", "SQL", "Fabric")
    SECONDARY = ("Tableau", "dbt", "Python", "Snowflake")

    def test_score_counts_core_and_secondary(self):
        r = skills_score("We use Power BI and DAX daily, plus Tableau and Python.",
                         self.CORE, self.SECONDARY)
        self.assertIsInstance(r, SkillResult)
        self.assertEqual(r.matched_core, ["Power BI", "DAX"])
        self.assertEqual(r.matched_secondary, ["Tableau", "Python"])
        self.assertAlmostEqual(r.score, 0.75 * 2 / 4 + 0.25 * 2 / 4)

    def test_empty_lists_score_zero_without_dividing(self):
        r = skills_score("Power BI", (), ())
        self.assertEqual((r.score, r.matched_core, r.matched_secondary), (0.0, [], []))

    def test_html_is_stripped(self):
        html = ("<p>Build <b>Power&nbsp;BI</b> models in <li>DAX</li> &amp; SQL</p>"
                "<script>var Fabric = 1;</script><!-- Tableau -->")
        r = skills_score(html, self.CORE, self.SECONDARY)
        self.assertEqual(r.matched_core, ["Power BI", "DAX", "SQL"])
        self.assertEqual(r.matched_secondary, [])

    def test_escaped_html_is_stripped(self):
        r = skills_score("&lt;li&gt;DAX&lt;/li&gt;&lt;p&gt;Fabric&lt;/p&gt;", self.CORE, ())
        self.assertEqual(r.matched_core, ["DAX", "Fabric"])

    def test_word_boundary_sql_not_in_nosql(self):
        self.assertEqual(skills_score("Experience with NoSQL stores.", ("SQL",), ()).matched_core, [])
        self.assertEqual(skills_score("Experience with MySQL.", ("SQL",), ()).matched_core, [])
        self.assertEqual(skills_score("Strong SQL, and NoSQL.", ("SQL",), ()).matched_core, ["SQL"])
        self.assertEqual(skills_score("Python/SQL/Spark", ("SQL",), ()).matched_core, ["SQL"])

    def test_terms_with_symbols(self):
        text = "C# and C++ services, CI/CD, T-SQL, .NET, Power BI Service."
        for term in ("C#", "C++", "CI/CD", "T-SQL", ".NET", "Power BI"):
            self.assertEqual(skills_score(text, (term,), ()).matched_core, [term], term)
        for text, term in (("Fabricate", "Fabric"), ("ASP.NET", ".NET"),
                           ("PowerBI", "Power BI"), ("DAXX", "DAX")):
            self.assertEqual(skills_score(text, (term,), ()).matched_core, [], text)

    def test_plain_plural_matches(self):
        r = skills_score("Design semantic models, row-level security and dashboards.",
                         ("semantic model", "Row Level Security", "dashboard"), ())
        self.assertEqual(len(r.matched_core), 3)
        self.assertEqual(skills_score("Many SQLs", ("SQL",), ()).matched_core, ["SQL"])
        self.assertEqual(skills_score("modelling", ("modeling",), ()).matched_core, [])

    def test_case_insensitive_and_flexible_spacing(self):
        r = skills_score("power   bi\nand microsoft FABRIC", ("Power BI", "Fabric"), ())
        self.assertEqual(r.matched_core, ["Power BI", "Fabric"])

    def test_none_and_blank_terms(self):
        self.assertEqual(skills_score(None, ("SQL",), ()).score, 0.0)
        self.assertEqual(skills_score("SQL", ("", "  "), ()).matched_core, [])

    def test_hyphen_and_space_match_both_ways(self):
        for term, text in (("row-level security", "Row Level Security"),
                           ("Row Level Security", "row-level security"),
                           ("row-level security", "row\nlevel  security"),
                           ("self-service", "self service BI")):
            self.assertEqual(len(skills_score(text, (term,), ()).matched_core), 1, (term, text))
        self.assertEqual(skills_score("rowlevel security", ("row-level security",), ()).matched_core, [])

    def test_alias_group_counts_once_and_any_spelling_matches(self):
        core = (("Power BI", "PowerBI"), "SQL")
        for text in ("We use PowerBI.", "We use Power BI.", "Power BI, also PowerBI."):
            r = skills_score(text, core, ())
            self.assertEqual(r.matched_core, ["Power BI"], text)
            self.assertAlmostEqual(r.score, 0.375)
        self.assertEqual(skills_score("data modelling", (("data modeling", "data modelling"),),
                                      ()).matched_core, ["data modeling"])
        self.assertEqual(skills_score("nothing", core, ()).matched_core, [])
        both = skills_score("PowerBI and SQL", core, (("RLS", "row-level security"),))
        self.assertEqual(both.matched_core, ["Power BI", "SQL"])
        self.assertAlmostEqual(both.score, 0.75)

    def test_score_is_rounded_so_a_threshold_equal_to_it_passes(self):
        core = tuple(f"core{n}" for n in range(5))
        secondary = tuple(f"sec{n}" for n in range(5))
        text = "core0 core1 sec0 sec1 sec2"
        self.assertEqual(skills_score(text, core, secondary).score, 0.45)


def settings_with(threshold, core=("SQL", "DAX", "Power BI"), secondary=("Tableau",)):
    """The example settings with the skills block set, built the way test_scan_pipeline does."""
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "search.yml"
        text = (ROOT / "search.example.yml").read_text(encoding="utf-8")
        for key, value in (("skills_core", list(core)), ("skills_secondary", list(secondary)),
                           ("skills_threshold", threshold)):
            text, n = re.subn(rf"^{key}:.*$", f"{key}: {json.dumps(value)}", text, flags=re.MULTILINE)
            assert n == 1, key
        path.write_text(text, encoding="utf-8")
        return load_settings(path)


def fresh_tallies():
    counts = {"location": 0, "sponsorship": 0, "skills": 0}
    funnel = {"in_markets_and_open": 0, "described": 0, "past_sponsorship": 0, "past_skills": 0}
    return [], counts, funnel


def a_job(location, **extra):
    return {"url": "https://example.com/j/1", "title": "Data Analyst", "company": "Acme",
            "location": location, **extra}


class CheckJobTests(unittest.TestCase):
    def test_check_job_drops_other_market(self):
        job = a_job("Mumbai, India")
        drops, counts, funnel = fresh_tallies()
        self.assertIsNone(check_job(job, "SQL and DAX", S, drops, counts, funnel))
        self.assertEqual(counts, {"location": 1, "sponsorship": 0, "skills": 0})
        self.assertEqual(funnel["in_markets_and_open"], 0)
        self.assertEqual(len(drops), 1)
        self.assertEqual(drops[0]["reason"], "location")
        self.assertEqual(drops[0]["key"], make_key("Acme", "Data Analyst", job["url"]))
        self.assertEqual({k: drops[0][k] for k in ("url", "title", "company", "location")},
                         {k: job[k] for k in ("url", "title", "company", "location")})

    def test_check_job_drops_abroad_refusing_sponsorship(self):
        drops, counts, funnel = fresh_tallies()
        result = check_job(a_job("London, UK"), "We do not sponsor visas.", S, drops, counts, funnel)
        self.assertIsNone(result)
        self.assertEqual(counts["sponsorship"], 1)
        self.assertEqual([d["reason"] for d in drops], ["sponsorship"])
        self.assertEqual(funnel["in_markets_and_open"], 1)
        self.assertEqual(funnel["past_sponsorship"], 0)

    def test_check_job_keeps_abroad_not_stated(self):
        drops, counts, funnel = fresh_tallies()
        result = check_job(a_job("London, UK"), "Build dashboards in SQL.", S, drops, counts, funnel)
        self.assertEqual(result, {"market": "abroad", "sponsorship": "not_stated",
                                  "description_available": True, "skills_score": None})
        self.assertEqual(drops, [])
        self.assertEqual(funnel, {"in_markets_and_open": 1, "described": 1,
                                  "past_sponsorship": 1, "past_skills": 1})

    def test_check_job_drops_below_skills_threshold(self):
        s = settings_with(0.9)
        drops, counts, funnel = fresh_tallies()
        result = check_job(a_job("Bengaluru, India"), "We use Excel only.", s, drops, counts, funnel)
        self.assertIsNone(result)
        self.assertEqual(counts["skills"], 1)
        self.assertEqual(drops[0]["reason"], "skills")
        self.assertEqual(drops[0]["matched_core"], [])
        self.assertEqual(funnel["past_sponsorship"], 1)
        self.assertEqual(funnel["past_skills"], 0)

    def test_check_job_keeps_undescribed_unscored(self):
        s = settings_with(0.9)
        for description in (None, "", "<p> </p>"):
            drops, counts, funnel = fresh_tallies()
            result = check_job(a_job("London, UK"), description, s, drops, counts, funnel)
            self.assertEqual(result, {"market": "abroad", "sponsorship": "not_stated",
                                      "description_available": False, "skills_score": None}, description)
            self.assertEqual(drops, [])
            self.assertEqual(funnel["described"], 0)
            self.assertEqual(funnel["past_skills"], 1)

    def test_check_job_prefers_the_key_in_the_job(self):
        drops, counts, funnel = fresh_tallies()
        check_job(a_job("Mumbai, India", key="custom-key"), None, S, drops, counts, funnel)
        self.assertEqual(drops[0]["key"], "custom-key")


if __name__ == "__main__":
    unittest.main()
