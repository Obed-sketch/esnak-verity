# Esnak Verity — App Store Launch Plan (launch: 2027)

Recorded Dec 24, 2026. Price at launch: Free core + Pro $9.99/month, $79.99/year.

## Owner's steps (only Obed can do these)
1. Apple Developer Program — $99/year; Apple ID + identity verification in his name.
2. Google Play Console — $25 one-time; identity verification.
3. Approve the privacy policy (drafted by Hector; hosted publicly, e.g., GitHub Pages).
4. Seller entity for the paid tier: formation decision (Esnak gate), EIN, bank account.
5. Final approval of the store listing (name, description, screenshots).

## Hector's steps (on Obed's word)
1. Package the web app for both stores (Android package + iOS build), brand icons, splash screen.
2. Store assets: screenshots at required sizes, feature graphic, listing copy.
3. Privacy/data-safety disclosures from actual behavior: files read on-device; text sent only to LanguageTool and the scholarly APIs (Crossref, DataCite, OpenAlex, arXiv, Open Library, Google Books); nothing stored, nothing sold.
4. Test build on Obed's phone before submission.

## Sequence
Developer accounts → packaging → privacy + listing → owner's test build → submit.
File Google first (review can take weeks; Apple usually days).

## Growth Playbook — adopted from the Hinge teardown (decided Dec 25, 2026)

Source: a reverse-engineering breakdown of the Hinge app (621 feature flags, paid Standouts/Roses, propensity-to-subscribe model). Verdict by Obed and Hector: adopt the funnel discipline, never the manipulation. Verity is an episodic tool for authors, not a daily habit app, and its brand is trust.

**ADOPT (3)**
1. **Gift Audits** (from Roses): every Pro member can gift 3 full Deep Audits per month to fellow authors. Near-zero marginal cost (on-device + free APIs); recipients experience the full product and arrive at the paywall pre-convinced.
2. **Ask at the celebration** (from the propensity model): the Pro invitation is triggered at success moments — right after a clean whole-book report — never mid-error or mid-frustration.
3. **Founding Author cohort** (from new-user boost): the first 100 Pro members lock $9.99 for life, with a Founding badge. The price lock is a real, permanent commitment and must be honored in the books from day one.

**ADOPT WITH GUARDRAILS (2)**
4. **Verified Shelf** (from Standouts): a public shelf/badge for books that passed a full audit. Guardrails: strictly opt-in, only after the book is published, revocable at any time. Never default, never pressured — unpublished manuscripts are private.
5. **Unfinished-work nudges** (from "Your Turn"): at most one nudge per project per week ("Chapter 4 still has 12 unverified citations"), off in one tap, and none at all to free users who have gone quiet.

**REJECTED (1)**
6. **Deadline Rush** (from Boosts): selling priority processing. Rejected because Verity's checks run on-device in minutes — there is no real queue to jump, so a rush fee would be manufactured scarcity. May return only if a real human-review service exists.

**Underlying rule:** Hinge's mechanics run on surveillance. Verity's promise is "your manuscript never leaves your phone." All product analytics must therefore be anonymous, minimal, and disclosed on the store page. Funnel events to instrument from day one: First_Check_Run, Report_Downloaded, Humanizer_Accepted, Book_Completed, Pro_Started, Gift_Audit_Sent, Gift_Audit_Redeemed.

© 2026 Obed Mireku — All Rights Reserved.
