# GameHub R.10

Base commit: 25c823d. Ready for local visual review. No schema changes.

## Completed

- Explore and My Library link to eligible game communities. The catalog loads group counts in batches.
- Game Details previews published discussions and the next supervised practice activity.
- Home and profile link to My schedule. Friends can open shared favorites after mutual consent.
- Community overview prioritizes rules and upcoming activities over duplicate game descriptions.

## Checks

- Django: 656 tests passed in isolation. JavaScript: 113 tests passed.
- Browser checks used synthetic data. Live IGDB and Steam traffic was not validated.
- Checked 80 catalog entries, scrolling, returning from game details, keyboard navigation,
  replies, participation, city filters and session changes.
- The combined patch was tested in both directions against the base files.

## Resume

Review Explore, Game Details, Home, My schedule, Library and Friends on the local site.
Check that a nonmember sees Open community without being joined automatically.
After local approval, commit R.10 including this file. Next planned stage is R.11
for technical review and regression tests. No original data or legacy modes were deleted.

# GameHub R.11

R.10 merged on main at 63ac7f0. R.11 changes are based on that commit.

## Technical review

- Home and rating comparisons now share a single rule for eligible friendships.
  Ambiguous pairs, inactive accounts and blocked comparisons are excluded.
  Mutual consent is still required to display shared favorites.
- Personal catalog, game details, friend requests and player searches use no-store.
  Deactivated profiles cannot be opened or targeted with new friend requests.
- Community summaries count members and check membership in one grouped query.
  Home and catalog previews share the published discussion filter.
- Four regression tests cover consent withdrawal, duplicate relationships,
  inactive accounts and response caching.

## Validation

- 660 Django tests and 113 JavaScript tests passed. Browser checks covered 37 views
  and states at five desktop widths from 1280 to 2560 pixels.
- Local measurement with 12 games, 11 memberships and no friends. SQL statements
  before and after: catalog JSON 10 to 9, catalog HTML 14 to 13, Game Details 13 to 12,
  Home 18 to 17, Friends 5 to 5. This is a query count, not a latency benchmark.
- A fresh isolated SQLite database applied all 30 games migrations. Integrity check
  returned ok and the foreign key check returned no violations.
- Synthetic browser scenarios included session changes, 80 unique catalog cards,
  history restoration, event participation, city filters and private team navigation
  through Home and My Library, reload, Back and Forward.

## Scope and next steps

The original SQLite database, legacy demo modes and ranking formulas are unchanged.
No schema changes. Live Steam and IGDB calls, production deployment, credential
rotation and Codespaces verification are outside this local check.
The local HTTP configuration retains Django deployment warnings W004, W008, W012
and W016. Configure HTTPS, secure cookies and an appropriate HSTS policy before
public deployment, then check the deployment settings again.

Review the changes locally before committing. Before any later edits, rollback is
available with git apply --reverse --check followed by git apply --reverse on the
same patch. After approval, proceed to R.12 documentation and defense preparation.
