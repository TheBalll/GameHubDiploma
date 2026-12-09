# City Gaming Communities

Phase G uses a fresh temporary SQLite database and synthetic accounts. The default GameHub database stays at its current schema until a separately approved migration.

Start the demo with `python manage.py run_community_demo` and enter a temporary password of at least 12 characters. The command displays progress, the sign-in URL at `http://127.0.0.1:8765/login/?next=/communities/`, and four usernames generated for that run. `--port` selects another loopback port. The demo uses separate session and CSRF cookies. Stop the server with Ctrl+C to remove its temporary database and cover assets.

Use Demo Player 01 to compare Sofia, Burgas and Varna in Discover Communities. Select a genre in each Gaming DNA map, then compare the recommendation reasons. Visit Pleven for the insufficient-data state and Varna for a snapshot with no upcoming events. Open Star Foundry from Sofia to find its approved Related Discussions. My Communities and My Contributions include seeded memberships, interests and contributions for the player. Demo Observer can browse and report, Demo Organizer can submit sample events, and Demo Moderator can review content in Django Admin.

The four interactive roles use Django's configured password hasher. The other synthetic participants have unusable passwords and provide deterministic fixture data. Guest and newly registered accounts use generic game cover fallbacks. Upcoming Games reports the offline demo state. The local artwork and Communities routes retain their access guard.

Run the browser checks with `python tests/browser/run_community_acceptance.py --chrome <chrome-path> --node <node-path>`. Chrome and Node are used only for the acceptance checks. The runner provisions its own database, sends synthetic credentials through a local process pipe, and uses an isolated headless Chrome profile.

## Foreign keys

| Child | Parent | On delete |
| --- | --- | --- |
| CommunityMembership.community | Community | PROTECT |
| CommunityMembership.user | User | Schema-aware PROTECT |
| CommunityGameInterest.membership | CommunityMembership | CASCADE |
| CommunityGameInterest.game | Game | Schema-aware PROTECT |
| CommunityPost.community | Community | PROTECT |
| CommunityPost.author | User | Schema-aware PROTECT |
| CommunityPost.game | Game | Schema-aware SET_NULL |
| CommunityComment.post | CommunityPost | PROTECT |
| CommunityComment.author | User | Schema-aware PROTECT |
| CommunityPostLike.post | CommunityPost | CASCADE |
| CommunityPostLike.user | User | Schema-aware PROTECT |
| CommunityEvent.community | Community | PROTECT |
| CommunityEvent.organizer | User | Schema-aware PROTECT |
| CommunityEvent.game | Game | Schema-aware PROTECT |
| CommunityReport.reporter | User | Schema-aware PROTECT |
| CommunityReport.post/comment/event | CommunityPost/CommunityComment/CommunityEvent | PROTECT |

Schema-aware PROTECT uses the physical table whenever it exists. An absent table is allowed on schema 0021. An absent table with 0022 recorded is an error. All foreign keys use database constraints. Parent delete previews disclose no community records. Existing GameHub ownership, library and review relations retain their deletion and merge rules. A catalog merge refuses to delete a source referenced by interests or events inside the same transaction. With schema 0023 installed, the merge transfers related discussions to the canonical game in that transaction. Standalone deletion of a linked game clears its optional discussion link. The published statistics contain catalog identifiers for display. A missing catalog record is omitted when displaying the snapshot.

Migration 0023 adds the optional discussion game foreign key and an index for finding recent approved discussions per game. Existing posts retain a null game. The original workspace database keeps its existing migration state.

Community removal happens through deactivation. Post, comment and event removal uses a timestamp. This preserves report targets and prevents the content from appearing in ordinary views.

## Phase J follow-up

Phase F checks that the SQLite file differs from the original. A separate copy of the real database can satisfy that check when combined with the other Phase F demo settings. Review demo provenance for Phase F before any broader deployment. Phase G has its own fresh-database guard.
