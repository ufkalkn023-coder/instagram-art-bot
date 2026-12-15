# Copy and cover rules: what is hard, what the review judges

Owner decision 2026-12-15: code stops only what is broken, wrong or risky; style is editorial
judgement. For curated copy that an Opus review promoted (spec writer, `copy_record.review`),
style findings are notes for the reviewer. Hand-written and model copy keep every rule.

| Rule | Where | Kind | Status for reviewed copy | Why |
|---|---|---|---|---|
| At most 10 carousel items (cover + 9 works) | `src/carousel_policy.py` | Platform | Hard | Instagram Graph API limit |
| Caption at most 2,200 characters | `src/carousel_caption.py`, spec floor | Platform | Hard | Instagram limit |
| Slide size 1080x1350, files intact | `src/carousel_preflight.py` | Platform | Hard | Rendering and publishing |
| Public domain or CC0 images, verified rights | `src/autonomous_gate.py` rights | Risk | Hard | Legal |
| Credit dates match museum records | `credit_date_not_original` | Truth | Hard | Credits are rebuilt from records |
| Keep "(?)" attribution marks | `attribution_question_mark_dropped` | Truth | Hard | Attribution honesty |
| No text copied from YouTube research briefs | `copied_from_research_brief` | Risk | Hard | Copyright |
| No work published in the last 90 days or already queued | repetition | Product | Hard | Feed variety |
| Cover claims (technique, subject) must fit the cover work | publish gate `review_required` | Truth | Hard | Caught a real error (Zorn, cover says etching over an oil) |
| No em dash | everywhere | Owner rule | Hard | AGENTS.md viewer-copy rule |
| Watermarks, URLs in prose | `find_surface_safety_violations` | Risk | Hard | Spam and safety |
| AI-slop phrase list (151 phrases + clichés) | `carousel_copy`, gate `banned_cliche` | Style | Review note | Written to restrain template and Gemini copy |
| Numeric date ranges in prose | `numeric_date_range_in_prose` | Style | Review note | House style; the review applies it |
| Spaced dash used as punctuation | `sentence_dash` | Style | Review note | House style |
| Topic word on the cover | `topic_term_not_on_cover` | Style | Review note | "Bassano's dogs" is a good cover without it |
| Heuristic year/name match in prose | `caption_fact_errors` | Truth heuristic | Review note | False alarms (Dürer 1507, Klimt 1905); the review checks each against sources |
| Cover headline 4 to 8 words | `src/carousel_design.py` | Design | Removed: 2+ words and a three-line fit | The fit is the real constraint |
| Editorial quality gate (topic fit, metadata, headline specificity) | `src/editorial_quality_gate.py` | Mixed | Unchanged | Has not blocked Claude copy; audit next if it does |

Data: on 2026-12-15 the account had 4 posts in the current format (44 older ones). Caption
length, headline type and work count are to be compared with saves and reach once about 30
current-format posts have insights.
