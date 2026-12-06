# Official Tumblr API coverage ledger

Source: [Tumblr official API](https://github.com/tumblr/docs/blob/master/api.md), blob `0f3111099f0dbcd3405c90738647bef9fc6abe47`; 60 non-OAuth method-table rows. This is a route coverage audit, not a declaration of full parameter coverage or live provider success. R = new read registry (fixture tested on PR49), E = existing product operation (scope can be partial), A = equivalent supported NPF route, W = owner-confirmed write; distinguish independent state verification from provider acknowledgement, which does not satisfy a dependent step, M = missing. For R/W shorthand, prefix `tumblr_api.`. Community endpoints are beta; access must be verified per owner. No bypass of API limits, user consent or license. Each missing operation must be either implemented and tested or explicitly classified with actual evidence. Existing 79 IDs remain unchanged.

| ID | Method | Official route | Current source mapping / gap | Source |
|---|---|---|---|---|
| T01 | GET | `/v2/blog/{blog-identifier}/info` | R blog_info | [L624](https://github.com/tumblr/docs/blob/master/api.md#L624) |
| T02 | GET | `/v2/blog/{blog-identifier}/avatar[/size]` | R avatar (public PNG, validated size; live unverified) | [L772](https://github.com/tumblr/docs/blob/master/api.md#L772) |
| T03 | GET | `/v2/blog/{blog-identifier}/blocks` | R blocks | [L799](https://github.com/tumblr/docs/blob/master/api.md#L799) |
| T04 | POST | `/v2/blog/{blog-identifier}/blocks` | W block_add / block_anonymous (fixture tested in PR59) | [L870](https://github.com/tumblr/docs/blob/master/api.md#L870) |
| T05 | POST | `/v2/blog/{blog-identifier}/blocks/bulk` | W block_bulk; force=false (fixture tested in PR59) | [L897](https://github.com/tumblr/docs/blob/master/api.md#L897) |
| T06 | DELETE | `/v2/blog/{blog-identifier}/blocks` | W block_remove / block_anonymous_clear (fixture tested in PR59) | [L924](https://github.com/tumblr/docs/blob/master/api.md#L924) |
| T07 | GET | `/v2/blog/{blog-identifier}/likes` | R blog_likes | [L956](https://github.com/tumblr/docs/blob/master/api.md#L956) |
| T08 | GET | `/v2/blog/{blog-identifier}/following` | R blog_following | [L994](https://github.com/tumblr/docs/blob/master/api.md#L994) |
| T09 | GET | `/v2/blog/{blog-identifier}/followers` | E discovery.02 + R blog_followers | [L1022](https://github.com/tumblr/docs/blob/master/api.md#L1022) |
| T10 | GET | `/v2/blog/{blog-identifier}/followed_by` | R followed_by | [L1087](https://github.com/tumblr/docs/blob/master/api.md#L1087) |
| T11 | GET | `/v2/blog/{blog-identifier}/posts[/type]` | E discovery.01/04 + R blog_posts (explicit documented query conditions, existing public candidate owner) | [L1125](https://github.com/tumblr/docs/blob/master/api.md#L1125) |
| T12 | GET | `/v2/blog/{blog-identifier}/posts/queue` | R queue | [L1803](https://github.com/tumblr/docs/blob/master/api.md#L1803) |
| T13 | POST | `/v2/blog/{blog-identifier}/posts/queue/reorder` | W queue_reorder (bounded state readback; fixture tested in PR59) | [L1827](https://github.com/tumblr/docs/blob/master/api.md#L1827) |
| T14 | POST | `/v2/blog/{blog-identifier}/posts/queue/shuffle` | W queue_shuffle (provider ack only; fixture tested in PR59) | [L1850](https://github.com/tumblr/docs/blob/master/api.md#L1850) |
| T15 | GET | `/v2/blog/{blog-identifier}/posts/draft` | R drafts | [L1864](https://github.com/tumblr/docs/blob/master/api.md#L1864) |
| T16 | GET | `/v2/blog/{blog-identifier}/posts/submission` | R submissions | [L1885](https://github.com/tumblr/docs/blob/master/api.md#L1885) |
| T17 | GET | `/v2/blog/{blog-identifier}/notifications` | R notifications | [L1929](https://github.com/tumblr/docs/blob/master/api.md#L1929) |
| T18 | POST | `/v2/blog/{blog-identifier}/post` | W post_legacy_create (legacy wire, including local media) | [L1995](https://github.com/tumblr/docs/blob/master/api.md#L1995) |
| T19 | POST | `/v2/blog/{blog-identifier}/post/edit` | W post_legacy_edit (legacy wire, including local media) | [L2088](https://github.com/tumblr/docs/blob/master/api.md#L2088) |
| T20 | POST | `/v2/blog/{blog-identifier}/post/reblog` | E engagement.03 + W post_legacy_reblog | [L2114](https://github.com/tumblr/docs/blob/master/api.md#L2114) |
| T21 | POST | `/v2/blog/{blog-identifier}/posts` | E publisher.07/08 + W post_npf_create / post_npf_reblog | [L2157](https://github.com/tumblr/docs/blob/master/api.md#L2157) |
| T22 | GET | `/v2/blog/{blog-identifier}/posts/{post-id}` | R post; existing publisher/engagement readback | [L2321](https://github.com/tumblr/docs/blob/master/api.md#L2321) |
| T23 | PUT | `/v2/blog/{blog-identifier}/posts/{post-id}` | E publisher.10 + W post_npf_edit | [L2373](https://github.com/tumblr/docs/blob/master/api.md#L2373) |
| T24 | POST | `/v2/blog/{blog-identifier}/post/delete` | E publisher.11 + W post_delete | [L2416](https://github.com/tumblr/docs/blob/master/api.md#L2416) |
| T25 | POST | `/v2/blog/{blog-identifier}/posts/{post-id}/mute` | W post_mute (owner post-list state and bounded expiry readback) | [L2444](https://github.com/tumblr/docs/blob/master/api.md#L2444) |
| T26 | DELETE | `/v2/blog/{blog-identifier}/posts/{post-id}/mute` | W post_unmute (owner post-list state readback) | [L2445](https://github.com/tumblr/docs/blob/master/api.md#L2445) |
| T27 | GET | `/v2/blog/{blog-identifier}/notes` | R notes | [L2476](https://github.com/tumblr/docs/blob/master/api.md#L2476) |
| T28 | GET | `/v2/user/info` | R user_info | [L2567](https://github.com/tumblr/docs/blob/master/api.md#L2567) |
| T29 | GET | `/v2/user/limits` | R limits | [L2628](https://github.com/tumblr/docs/blob/master/api.md#L2628) |
| T30 | GET | `/v2/user/dashboard` | R dashboard | [L2670](https://github.com/tumblr/docs/blob/master/api.md#L2670) |
| T31 | GET | `/v2/user/likes` | R user_likes | [L2720](https://github.com/tumblr/docs/blob/master/api.md#L2720) |
| T32 | GET | `/v2/user/following` | E discovery.03 + R user_following | [L2750](https://github.com/tumblr/docs/blob/master/api.md#L2750) |
| T33 | POST | `/v2/user/follow` | E engagement.05 | [L2816](https://github.com/tumblr/docs/blob/master/api.md#L2816) |
| T34 | POST | `/v2/user/unfollow` | E engagement.07 + W tumblr_api.unfollow; explicit owner target and readback | [L2839](https://github.com/tumblr/docs/blob/master/api.md#L2839) |
| T35 | POST | `/v2/user/like` | E engagement.01; explicit first-party URL or saved candidate | [L2857](https://github.com/tumblr/docs/blob/master/api.md#L2857) |
| T36 | POST | `/v2/user/unlike` | E engagement.07 + W tumblr_api.unlike; explicit owner target and readback | [L2876](https://github.com/tumblr/docs/blob/master/api.md#L2876) |
| T37 | GET | `/v2/user/filtered_tags` | R filtered_tags | [L2899](https://github.com/tumblr/docs/blob/master/api.md#L2899) |
| T38 | POST | `/v2/user/filtered_tags` | W filter_tag_add (single/batch) | [L2900](https://github.com/tumblr/docs/blob/master/api.md#L2900) |
| T39 | DELETE | `/v2/user/filtered_tags/{tag}` | W filter_tag_remove | [L2901](https://github.com/tumblr/docs/blob/master/api.md#L2901) |
| T40 | GET | `/v2/user/filtered_content` | R filtered_content | [L2981](https://github.com/tumblr/docs/blob/master/api.md#L2981) |
| T41 | POST | `/v2/user/filtered_content` | W filter_content_add (single/batch) | [L2982](https://github.com/tumblr/docs/blob/master/api.md#L2982) |
| T42 | DELETE | `/v2/user/filtered_content` | W filter_content_remove | [L2983](https://github.com/tumblr/docs/blob/master/api.md#L2983) |
| T43 | GET | `/v2/tagged` | E discovery.05 + R tagged | [L3059](https://github.com/tumblr/docs/blob/master/api.md#L3059) |
| T44 | GET | `/v2/communities` | R communities | [L3085](https://github.com/tumblr/docs/blob/master/api.md#L3085) |
| T45 | GET | `/v2/communities/{community-handle}` | R community_info (optional edit context; sanitized settings) | [L3110](https://github.com/tumblr/docs/blob/master/api.md#L3110) |
| T46 | PUT | `/v2/communities/{community-handle}` | W community_settings (typed single setting; handle rename acknowledgement only) | [L3272](https://github.com/tumblr/docs/blob/master/api.md#L3272) |
| T47 | GET | `/v2/communities/{community-handle}/timeline` | R community_timeline (beta envelope fixture; live schema and pagination unverified) | [L3316](https://github.com/tumblr/docs/blob/master/api.md#L3316) |
| T48 | GET | `/v2/communities/{community-handle}/members` | R community_members (official member filters retained through pagination) | [L3350](https://github.com/tumblr/docs/blob/master/api.md#L3350) |
| T49 | PUT | `/v2/communities/{community-handle}/members` | W community_join (free/pending invitation; owner-only invite-hash form) | [L3398](https://github.com/tumblr/docs/blob/master/api.md#L3398) |
| T50 | DELETE | `/v2/communities/{community-handle}/members/{blog-identifier}` | W community_leave / community_member_remove (other-member removal acknowledgement only) | [L3437](https://github.com/tumblr/docs/blob/master/api.md#L3437) |
| T51 | PUT | `/v2/communities/{community-handle}/members/{blog-identifier}` | W community_member_role (positive bounded readback) | [L3478](https://github.com/tumblr/docs/blob/master/api.md#L3478) |
| T52 | PUT | `/v2/communities/{community-handle}/invitations` | W community_invite (positive bounded readback) | [L3508](https://github.com/tumblr/docs/blob/master/api.md#L3508) |
| T53 | GET | `/v2/communities/{community-handle}/invitations` | R community_invites | [L3548](https://github.com/tumblr/docs/blob/master/api.md#L3548) |
| T54 | GET | `/v2/communities/{community-handle}/invitations/{blog-identiifer}` | R community_invite_status; owner only | [L3582](https://github.com/tumblr/docs/blob/master/api.md#L3582) |
| T55 | DELETE | `/v2/communities/{community-handle}/invitations/{blog-identiifer}` | W community_invite_cancel / community_invite_decline (acknowledgement only) | [L3607](https://github.com/tumblr/docs/blob/master/api.md#L3607) |
| T56 | POST | `/v2/communities/{community-handle}/invite_hash` | W community_invite_regenerate (acknowledgement and returned owner-only link) | [L3634](https://github.com/tumblr/docs/blob/master/api.md#L3634) |
| T57 | PUT | `/v2/communities/{community-handle}/posts/{post-id}/reactions` | W community_reaction_add (named handle or resolved UUID; acknowledgement only) | [L3659](https://github.com/tumblr/docs/blob/master/api.md#L3659) |
| T58 | DELETE | `/v2/communities/{community-handle}/posts/{post-id}/reactions/{reaction-id}` | W community_reaction_remove (named handle or resolved UUID; acknowledgement only) | [L3697](https://github.com/tumblr/docs/blob/master/api.md#L3697) |
| T59 | PUT | `/v2/communities/{community-handle}/mute` | W community_mute (named handle or resolved UUID; acknowledgement only) | [L3719](https://github.com/tumblr/docs/blob/master/api.md#L3719) |
| T60 | DELETE | `/v2/communities/{community-handle}/mute` | W community_unmute (named handle or resolved UUID; acknowledgement only) | [L3741](https://github.com/tumblr/docs/blob/master/api.md#L3741) |

## Source owners

- R: `tumblrkit/official_operations.py`, existing `OfficialTransport` and OAuth.
- W: `tumblrkit/official_controls.py`, write-confirmation gate in `conversation.py` and `assistant.py`.
- E discovery: `tumblrkit/discovery.py`; engagement: `tumblrkit/engagement_runtime.py`; publishing: `tumblrkit/publisher_runtime.py`, `post_scheduler.py`.
- Fixture results do not establish real OAuth scopes or API availability. Verify live reads within existing quota; do not mutate live data as a test without explicit owner intent.

Community interaction controls use the existing shared management receipt table and fixed-path write authority. Beta API acknowledgement is not independent effect verification. Community UUID aliases use authenticated identity resolution and the existing handle receipt; live scopes and beta availability remain unverified.

Community administration uses typed allowlisted settings and owner confirmation, with no live write during tests. Named-handle and resolvable UUID forms are implemented. No provider acknowledgement alone satisfies a dependency. Member removal, role changes, link invalidation and privacy changes require the existing explicit confirmation.

Community read operations accept both documented named handles and opaque `t:` UUIDs (case preserved, exact identity readback for details). Community list and detail return validated UUIDs. Invitation capabilities in pasted URLs or labelled hashes are redacted before external AI use. Resolvable UUID writes use the canonical handle receipt and stable UUID wire path; no alias-specific receipt bypass is introduced.

Invite-code join uses the existing community_join ID via the authenticated owner-only form, a volatile one-shot confirmation, and the same membership receipt. No secret is passed to the model, conversation checkpoint or receipt digest. Model-generated invite hashes are not executable.

Post mute/unmute uses documented `muted` and `mute_end_timestamp` from the blog posts list with explicit ID and owner identity. Timed readback allows bounded clock/network skew around the durable original send time, not arbitrary future expiry; missing fields, unknown legacy send time and expired effects remain unverified. No live write has been tested.

The direct blog_posts operation supports type, exact ID, one/four tags, page limit, offset, before/after, order, NPF/legacy, text/raw, and reblog/notes request flags. It displays bounded summary data rather than exposing arbitrary provider fields. Explicit published state alone enters existing discovery storage and candidate controls. Timestamp pagination is marked partial rather than silently skipping ties.

UUID writes reserve the extra identity read within the unchanged hourly/daily cap. If the provider cannot resolve a private/unavailable community before membership, use the already supported named-handle invitation path. A legacy unresolved receipt on another handle with the same effect scope cannot be safely disambiguated and prevents an alias write until reconciled; known different UUIDs remain independently actionable.

Existing read routes now accept documented bounded limits, post filters, liked-before/after (exclusive of offset), dashboard type/since_id/NPF/reblog/notes flags, notes modes and microsecond conversation cursor, notification type/rollup/omit-ID filters, and single-post legacy/NPF format. Typed continuation preserves filters and never requests an arbitrary provider URL. Like timestamps come only from documented next cursor query parameters, not the original publication time. Optional forms are fixture-tested; provider-specific response envelopes still require live verification.

## 2026-12-06 extension audit

PR79–85: the 60 documented non-OAuth method rows now have direct route mappings; this is not full parameter or live effect coverage. Account switching is excluded by Master; existing authenticated owner and account authorization remain unchanged. Post reads include typed detail fields and untruncated text chunks. NPF/legacy post writes use typed payloads, local attachment/media-job references, existing confirmation and receipts. The initial 8 MiB attachment limit was extended in PR90–91 and PR93–94: media uploads are capped at 32 MiB for images, 64 MiB for audio/video; documents retain 8 MiB, saved media 256 MiB. Legacy image/audio limits still apply. These are app bounds, not provider maximums. Binary equality after provider conversion is not verified. Remaining: beta community cursor/envelope and live scopes, additional documented NPF fields/layouts and provider size ranges, actual provider selection and live effect verification across all operations, Android device acceptance, generalized durable continuation beyond the current plan limits. No unverified acknowledgement is promoted to independently verified effect.

Read continuation audit: community member rows preserve documented role/follow relationship and join timestamp; nonempty member/draft pages with continuation are explicitly partial. Blog following and likes use documented provider totals rather than treating short pages as exhaustion. Beta timeline cursor remains unverified; no invented cursor or URL following.

NPF media detail extension: accepts documented `cropped` and `has_original_dimensions` booleans, image `colors`, and bounded provider-specific audio/video `metadata` objects; consumption-only `original_dimensions_missing` remains rejected. Provider acceptance/readback of these fields remains unverified. Deprecated condensed layout is not sent; use rows `truncate_after`. Community timeline continuation lacks a documented query cursor; no invented pagination.
