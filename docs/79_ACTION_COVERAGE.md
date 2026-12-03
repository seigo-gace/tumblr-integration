# Tumblr 79-action existing-implementation coverage

Generated from the **actual** `tumblrkit/action_catalog.py` on `feat/initial-modular-core`, 2026-11-19. Names/IDs match the original `tumblr-chat-ux-catalog.zip`; no changes to six user-visible goals or 9 domain boundaries. This is a **routing inventory, not a completion score**. `UI navigation` only opens a related owner screen and may not complete the action; `Bridge action` only forwards an allowed action and may be unconfigured. All external Runtime and user acceptance remain **NOT VERIFIED**.

| ID | Original operation | Current source route | Evidence class |
|---|---|---|---|
| `account.01` | 接続状態を見る | UI `oauth_status` | Stored owner grant and explicit live-unverified status; source tested, live API pending |
| `account.02` | 接続を開始 | UI `oauth_connect` | Navigation only; individual action unverified |
| `account.03` | 再認証する | UI `oauth_connect` | Navigation only; individual action unverified |
| `account.04` | 操作権限を見る | UI `oauth_status` | Stored write consent only; current provider permission unverified |
| `account.05` | 設定を確認する | UI `oauth_settings`, read-only existing `/oauth/status` | Local OAuth configuration and saved grant independently reported; no live probe |
| `account.06` | 接続を解除する | UI `oauth_disconnect`, owner-confirmed `POST /oauth/disconnect` | Source only; local credential removal, remote revocation not performed |
| `discovery.01` | 新着を巡回 | UI `discovery` | Existing Discovery results and saved page delta; Source, runtime unverified |
| `discovery.02` | フォロワーを確認 | Bridge `tumblr.discover` | Bridge adapter contract only |
| `discovery.03` | フォロー先を巡回 | Bridge `tumblr.discover` | Bridge adapter contract only |
| `discovery.04` | 新しいブログを探す | Bridge `tumblr.discover` explicit `related:tag` via existing official tagged-post reader | Source only; provider acceptance pending |
| `discovery.05` | タグから探す | Bridge `tumblr.discover` | Bridge adapter contract only |
| `discovery.06` | 対象を登録・解除 | UI `discovery_targets`, `GET /discovery/excluded`, `POST /discovery/include`, existing exclude | Source only; runtime verification pending |
| `discovery.07` | 差分を見る | UI `discovery` | Existing Discovery results and saved page delta; Source, runtime unverified |
| `library.01` | 投稿一覧を見る | UI `library` | Conversation delivers saved page to existing Library panel; Source, runtime unverified |
| `library.02` | 画像・動画を開く | UI `library` | Conversation opens existing viewer; Source, runtime unverified |
| `library.03` | 既読にする | UI `library` | Navigation only; individual action unverified |
| `library.04` | お気に入りに登録 | UI `library` | Navigation only; individual action unverified |
| `library.05` | あとで見るに登録 | UI `library` | Navigation only; individual action unverified |
| `library.06` | 前回の続きから見る | UI `library` | Conversation resumes exact stored media index; Source, runtime unverified |
| `library.07` | 検索する | UI `library` | Conversation delivers existing search results; Source, runtime unverified |
| `library.08` | 登録を解除 | UI `library` | Navigation only; individual action unverified |
| `media.01` | 保存候補を見る | UI `library` | Conversation delivers saved candidate panel; Source, runtime unverified |
| `media.02` | 動画をMP4で保存 | UI `library` | Conversation requires a video selection before any download/job or cached return and returns verified MP4 file link; Source, runtime unverified |
| `media.03` | 画像を保存 | UI `library` | Conversation requires an image selection before any download/job or cached return and returns verified image file link; Source, runtime unverified |
| `media.04` | 保存状況を見る | UI `media_history` | Conversation delivers history panel; Source, runtime unverified |
| `media.05` | 保存失敗を再試行 | UI `media_history` | Conversation returns verified retry file link; Source, runtime unverified |
| `media.06` | 保存済みを探す | UI `media_history` | Conversation delivers filtered history; Source, runtime unverified |
| `media.07` | 容量を確認 | UI `media_history` | Conversation displays measured capacity; Source, runtime unverified |
| `engagement.01` | スキを付ける | Bridge `engagement.like` | Bridge adapter contract only |
| `engagement.02` | リブログ下書きを作る | UI `discovery`, owner `POST /catalog-operations` | Source only; local draft, no Tumblr write; runtime verification pending |
| `engagement.03` | リブログする | Bridge `engagement.reblog` | Bridge adapter contract only |
| `engagement.04` | フォロー候補を見る | UI `follow_candidates`, existing saved `/discovery/candidates`; follow requires separate existing Bridge confirmation | Source only; provider result unverified |
| `engagement.05` | フォローする | Bridge `engagement.follow` | Bridge adapter contract only |
| `engagement.06` | 交流履歴を見る | UI `engagement_history` | Conversation displays owner-private receipt rows and exact total; existing paginated history reachable from result, distinguishes confirmed/sent/reserved undo and readback-only reconciliation; Source, runtime unverified |
| `engagement.07` | 操作を取り消す | UI `engagement_history`, owner `POST /catalog-operations` | Source only; verified like/reblog/follow undo; runtime verification pending |
| `publisher.01` | 投稿文をゼロから作る | UI `drafts`, existing `POST /drafts` and owner compose | Existing store + explicit AI composition route; live provider acceptance pending |
| `publisher.02` | 元文を手直しする | UI `drafts`, existing `PUT /drafts` | Source only; runtime verification pending |
| `publisher.03` | 過去文から作り直す | UI `drafts`, owner `POST /catalog-operations` | Source only; new local draft, no publish; runtime verification pending |
| `publisher.04` | 画像・動画を添付 | UI `drafts`, owner `POST /catalog-operations` | Source only; binds saved image or completed MP4, no Tumblr upload; runtime verification pending |
| `publisher.05` | タグを提案 | UI `drafts`, owner `POST /catalog-operations` | Source only; observed Discovery tags only; runtime verification pending |
| `publisher.06` | プレビューする | UI `drafts` | UI + owned operation (Source; Runtime unverified) |
| `publisher.07` | 今すぐ投稿 | Bridge `tumblr.publish_draft` | JSON / NPF multipart + exact saved authoring approval and readback (Source; live provider unverified) |
| `publisher.08` | 予約投稿 | UI `drafts`, existing scheduled publisher | Saved authoring digest bound through due dispatch (Source; live provider unverified) |
| `publisher.09` | 予約を変更 | UI `drafts` | Navigation only; individual action unverified |
| `publisher.10` | 投稿を編集 | Bridge `tumblr.edit_post` | Text edit retains verified media/tags; explicit saved revision media use NPF multipart PUT with bound approval and readback (Source; live provider unverified) |
| `publisher.11` | 投稿を削除 | Bridge `tumblr.delete_post` | Bridge adapter contract only |
| `publisher.12` | 投稿結果を見る | Bridge `tumblr.reconcile_post` | Bridge adapter contract only |
| `campaign.01` | 新規企画を作る | UI `campaign` | Navigation only; individual action unverified |
| `campaign.02` | 企画文を作る | UI `campaign`, owner `POST /catalog-operations` | Existing AI authoring + authoritative local facts; Source, live provider unverified |
| `campaign.03` | 応募条件を設定 | UI `campaign`, `POST /campaigns` configure (pre-entry only) | Source only; runtime verification pending |
| `campaign.04` | 応募状況を見る | UI `campaign` | Existing conversation entry/cohort/quantity/rank view; source/CI tested, live entrant pending |
| `campaign.05` | 重複・無効候補を見る | UI `campaign`, `POST /campaigns` audit (bounded GATE recheck) | Existing conversation result view; Source, runtime unverified |
| `campaign.06` | 応募締切を変更 | UI `campaign` | Navigation only; individual action unverified |
| `campaign.07` | 抽選を実行 | UI `campaign` | Existing confirmed draw with ledger cohort/quantity/rank result; live campaign not run |
| `campaign.08` | 当選者へ通知 | UI `campaign`, owner `POST /catalog-operations` | Source only; existing outbox plus bound Telegram owner; runtime verification pending |
| `campaign.09` | 期限切れを確認 | UI `campaign`, `POST /campaigns` expiries (read-only preview) | Existing conversation result view; Source, runtime unverified |
| `campaign.10` | 繰り上げを行う | UI `campaign` | Existing same-cohort promotion and ledger result; live campaign not run |
| `campaign.11` | 企画を終了 | UI `campaign` | Navigation only; individual action unverified |
| `campaign.12` | 企画結果を見る | UI `campaign` | Existing ledger result and recipient delivery state; live claim/DM pending |
| `referral.01` | 紹介リンクを発行 | UI `referral` | Navigation only; individual action unverified |
| `referral.02` | ワンタッチ共有文を作る | UI `referral`, owner `POST /catalog-operations` | Existing AI authoring + authoritative local facts; Source, live provider unverified |
| `referral.03` | リンクを共有 | UI `referral`, owner `POST /catalog-operations` | Source: opaque reference preparation only; actual public GATE URL and attribution contract required before sending |
| `referral.04` | 紹介キャンペーンを設定 | UI `referral`, owner `POST /catalog-operations` | Source only; existing campaign ledger, tiers remain referral.06; runtime verification pending |
| `referral.05` | 紹介成立を確認 | existing conversation + ReferralManager.check_attribution | GATE membership recheck and existing attribution lookup; no uncredited member insertion; live owner verification pending |
| `referral.06` | 段階特典を設定 | UI `referral`, `POST /referrals` set_tier (before first code) | Source only; runtime verification pending |
| `referral.07` | 特典達成を確認 | UI `referral` | Existing conversation result view; Source, runtime unverified |
| `referral.08` | 付与履歴を見る | UI `referral` | Existing conversation result view; Source, runtime unverified |
| `referral.09` | 紹介リンクを停止 | UI `referral` | Navigation only; individual action unverified |
| `analytics.01` | 今日の集計 | Bridge `analytics.get_summary` | Bridge adapter contract only |
| `analytics.02` | 今週の集計 | Bridge `analytics.get_summary` | Bridge adapter contract only |
| `analytics.03` | 今月の集計 | Bridge `analytics.get_summary` | Bridge adapter contract only |
| `analytics.04` | 期間比較 | UI `analytics` | Conversation displays measured comparisons; Source, runtime unverified |
| `analytics.05` | フォロワー推移 | UI `analytics` | Conversation displays stored follower history; Source, runtime unverified |
| `analytics.06` | 投稿別反応 | UI `analytics` | Conversation displays saved mixed notes and own verified actions; Source, runtime unverified |
| `analytics.07` | キャンペーン成果 | UI `analytics` | Existing conversation result view; Source, runtime unverified |
| `analytics.08` | 紹介成果 | UI `analytics` | Existing conversation result view; Source, runtime unverified |
| `analytics.09` | Telegram流入経路 | UI `analytics`, owner `POST /catalog-operations` | Existing conversation result view; Source, runtime unverified |
| `analytics.10` | 未分類流入を見る | UI `analytics`, owner `POST /catalog-operations` | Existing conversation result view; Source, runtime unverified |
| `analytics.11` | レポートを出す | UI `analytics` | Existing conversation result view; Source, runtime unverified |

## Counts and verification contract

- Exactly 79 catalog IDs. 65 link to an owner UI, 14 link to a Bridge contract, 0 have no route. These counts **do not equal implemented actions**. Totals reconciled to the actual catalog on 2026-11-27; a catalog route is not runtime acceptance.
- Verified source deltas in this change unit: `library.07` searched via existing Discovery DB; `analytics.04` measured matched period comparison; `media.05` explicit failed-save retry via existing MediaSave; `media.06` candidate-ID scoped save history; `media.07` actual storage capacity readback; `referral.07` existing GATE tier-progress ledger report; `analytics.11` owner-only measured CSV export; `engagement.06` owner-private receipt history. Each still requires actual runtime/browser acceptance.
- Existing `tests/test_action_catalog.py` protects 79 IDs and prohibits treating disconnected actions as executed. New tests independently cover implemented owned operations; no faked provider, GATE, or Telegram response is accepted as live.
- Exact owners, stores, dependency mapping and deployment boundaries are in [NINE_MODULE_SOURCE_MAP.md](NINE_MODULE_SOURCE_MAP.md); authoritative UX examples remain the original supplied catalog. Never replace implementation with route documentation.

- `publisher.06`: original draft cards now show read-only source-text preview with status and digest via existing private draft store and authenticated endpoint; separate confirmed publishing remains required. Conversation preview now shows the full saved text and stored attachment/media IDs and tags. Both chat and draft-card preview now have source-level image/video rendering via authenticated same-origin file endpoints; actual browser playback acceptance remains NOT VERIFIED.

- `analytics.06`: verifies a selected saved Discovery candidate, reports only the most recent Tumblr note-count snapshot and separately this app's verified personal engagement receipts. Notes do NOT mean likes-only count, and no real-time API or invented impressions.

- Registered-tag patrol (existing discovery.01/.05 and engagement.05): all saved tag checkpoints, explicit fresh page per tag, bounded automatic browser continuation without silent truncation, individual failures reported; no automatic retry or unconfirmed follow. Source; live provider unverified.

## 2026-12-03 JST — functional acceptance supersedes the historical navigation inventory

The rows above preserve the original catalog and historical routing inventory; their older "navigation only" descriptions are not current source implementation gaps. Current executable acceptance is the actual authenticated `/assistant` → conversation/AI response → owner/Bridge implementation → result/store checks in the existing tests:

- Account, library and analytics: `tests/test_assistant_acceptance_account_library_analytics.py`.
- Discovery and engagement: `tests/test_assistant_acceptance_discovery_engagement.py`.
- Publisher and media: `tests/test_assistant_acceptance_publisher_media.py` (real FFmpeg).
- Campaign and referral: `tests/test_assistant_acceptance_campaign_referral.py` (synthetic test data only).
- Exact 79-ID set through actual AI JSON parser and dispatch: `tests/test_assistant_acceptance_model_route.py`. Model and external service responses are explicitly fixtures; no external writes are inferred. All six goal shortcuts and composite operations are exercised.
- Actual free-router single-operation and ordered composite inference with real local SQLite readback: [single](https://github.com/seigo-gace/tumblr-integration/actions/runs/47060603565), [composite](https://github.com/seigo-gace/tumblr-integration/actions/runs/47064702020). Representative actual inference is not all 79 live utterances or all external operations verified.
- Exact latest source/CI and remaining runtime evidence are in the existing [PR #1 Current](https://github.com/seigo-gace/tumblr-integration/pull/1). Production acceptance, account/provider authorization and real external results stay separate. Actual campaign operation is not a development-completion prerequisite.
