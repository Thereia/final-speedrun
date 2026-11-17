# Graph Report - final-speedrun  (2026-11-17)

## Corpus Check
- cluster-only mode — file stats not available

## Summary
- 1543 nodes · 3286 edges · 98 communities (79 shown, 19 thin omitted)
- Extraction: 94% EXTRACTED · 6% INFERRED · 0% AMBIGUOUS · INFERRED: 199 edges (avg confidence: 0.89)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `558da85f`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- Community 0
- Community 1
- Community 2
- Community 3
- Community 4
- Community 5
- Community 6
- Community 7
- Community 8
- Community 9
- Community 10
- Community 11
- Community 12
- Community 13
- Community 14
- Community 15
- Community 16
- Community 17
- Community 18
- Community 19
- Community 20
- Community 21
- Community 22
- Community 23
- Community 24
- Community 25
- Community 26
- Community 27
- Community 28
- Community 29
- Community 30
- Community 31
- Community 32
- Community 33
- Community 34
- Community 35
- Community 36
- Community 37
- Community 38
- Community 39
- Community 40
- Community 41
- Community 42
- Community 43
- Community 44
- Community 45
- Community 46
- Community 47
- Community 48
- Community 49
- Community 50
- Community 51
- Community 52
- Community 53
- Community 54
- Community 55
- Community 56
- Community 57
- Community 58
- Community 59
- Community 60
- Community 61
- Community 62
- Community 63
- Community 64
- Community 65
- Community 66
- Community 67
- Community 68
- Community 69
- Community 70
- Community 71
- Community 72
- Community 73
- Community 74
- Community 75
- Community 76
- Community 77
- Community 78
- Community 79
- Community 80
- Community 81
- Community 82
- Community 83
- Community 84
- Community 85
- Community 86
- Community 88
- Community 89
- Community 90
- Community 91
- Community 97

## God Nodes (most connected - your core abstractions)
1. `NotebookService` - 27 edges
2. `make_db()` - 27 edges
3. `headers_for()` - 26 edges
4. `db()` - 24 edges
5. `cleanup_user()` - 24 edges
6. `FakeRedis` - 23 edges
7. `make_client()` - 23 edges
8. `test_history_survives_restart_with_new_instances()` - 23 edges
9. `ChatClient` - 22 edges
10. `unique_user()` - 21 edges

## Surprising Connections (you probably didn't know these)
- `useAuthStore` --indirect_call--> `logout()`  [INFERRED]
  frontend/src/stores/auth.ts → frontend/src/views/NotebooksHome.vue
- `useChatStore` --indirect_call--> `selectConversation()`  [INFERRED]
  frontend/src/stores/chat.ts → frontend/src/views/NotebookWorkspace.vue
- `FileIngestionService` --uses--> `Chunk`  [INFERRED]
  backend/parsers/ingestion.py → backend/storage/models.py
- `FileIngestionService` --uses--> `DocumentFile`  [INFERRED]
  backend/parsers/ingestion.py → backend/storage/models.py
- `PreferenceManager` --uses--> `UserPreference`  [INFERRED]
  backend/preferences/manager.py → backend/storage/models.py

## Import Cycles
- None detected.

## Communities (98 total, 19 thin omitted)

### Community 0 - "Community 0"
Cohesion: 0.06
Nodes (48): Chunk, Conversation, DocumentFile, Message, Notebook, NotebookFile, UserPreference, cleanup_user() (+40 more)

### Community 1 - "Community 1"
Cohesion: 0.06
Nodes (31): stage(), build_graph(), route_by_path(), analyze_exam_points(), analyze_understanding_gaps(), compose_response(), _emit(), execute_tools() (+23 more)

### Community 2 - "Community 2"
Cohesion: 0.06
Nodes (24): results, streamRequests, conversations, DIST, files, frame(), messagesByConversation, MIME (+16 more)

### Community 3 - "Community 3"
Cohesion: 0.07
Nodes (19): chat_deps(), client(), _FakeGraph, _FakeManager, _headers(), manager(), redis(), test_blacklisted_access_token_is_rejected() (+11 more)

### Community 4 - "Community 4"
Cohesion: 0.10
Nodes (20): headers_for(), parse_sse(), deps(), Deps, _drive_asgi(), _FailingGraph, _seed_sources(), test_chat_request_contract_has_no_user_id_or_document_ids() (+12 more)

### Community 5 - "Community 5"
Cohesion: 0.10
Nodes (10): FakeIngestion, FakeLearner, FakeLLM, FakeNotebookService, install_agent_deps(), install_api_deps(), deps(), Deps (+2 more)

### Community 6 - "Community 6"
Cohesion: 0.12
Nodes (16): chat(), chat_stream(), ChatRequest, ChatResponse, _frame(), _sse_frames(), _turn(), ChatResult (+8 more)

### Community 7 - "Community 7"
Cohesion: 0.10
Nodes (14): create_notebook(), delete_notebook(), get_notebook(), list_notebooks(), NotebookCreateRequest, NotebookDetail, NotebookFileItem, NotebookListResponse (+6 more)

### Community 8 - "Community 8"
Cohesion: 0.10
Nodes (17): @vue/test-utils@^2.6.0, TokenResponse, useAuthStore, postMock, TOKENS, api, chatApi, CONVERSATION (+9 more)

### Community 9 - "Community 9"
Cohesion: 0.17
Nodes (5): BaseParser, ParsedChunk, ParsedDocument, DocxParser, PDFParser

### Community 10 - "Community 10"
Cohesion: 0.17
Nodes (14): _blacklist_token(), _issue_tokens(), login(), LoginRequest, logout(), refresh_access_token(), RefreshRequest, register() (+6 more)

### Community 11 - "Community 11"
Cohesion: 0.10
Nodes (6): remove_file_from_notebook(), upload_file_to_notebook(), UploadFileResponse, get_current_claims(), get_current_user(), _unauthorized()

### Community 12 - "Community 12"
Cohesion: 0.12
Nodes (10): FakeRedis, FakeUser, _patch(), test_login_rejects_inactive_user(), test_login_returns_429_when_locked_out(), test_login_success_clears_counter(), test_login_wrong_password_increments_counter_with_ttl(), test_refresh_rejects_access_token() (+2 more)

### Community 13 - "Community 13"
Cohesion: 0.11
Nodes (23): devDependencies, jsdom@^31.0.1, @types/katex@^0.16.8, @types/markdown-it@^14.0.0, typescript@^5.3.0, vite@^5.0.0, @vitejs/plugin-vue@^5.0.0, vitest@^3.2.4 (+15 more)

### Community 14 - "Community 14"
Cohesion: 0.13
Nodes (6): AppException, AuthException, NotFoundException, PermissionException, ValidationError, app_error()

### Community 15 - "Community 15"
Cohesion: 0.09
Nodes (10): client(), _RecordingGraph, redis(), test_conversation_list_is_scoped_and_counted(), test_conversation_messages_include_sources(), test_conversation_title_comes_from_first_question(), test_messages_are_persisted_with_role_and_sources(), test_messages_of_foreign_conversation_are_404() (+2 more)

### Community 16 - "Community 16"
Cohesion: 0.17
Nodes (16): createNotebook(), CreateNotebookResponse, deleteNotebook(), getNotebook(), listNotebooks(), ListNotebooksResponse, NotebookDetail, NotebookSummary (+8 more)

### Community 17 - "Community 17"
Cohesion: 0.14
Nodes (12): _completion(), _install_client(), handler(), _Msg, _reply(), _sse_body(), _state(), test_compose_response_uses_openai_message_roles() (+4 more)

### Community 18 - "Community 18"
Cohesion: 0.12
Nodes (11): create_access_token(), decode_token(), test_create_access_token_expiry_window(), test_create_access_token_roundtrip(), test_create_access_token_unique_jti(), test_decode_token_rejects_expired_token(), test_decode_token_rejects_foreign_signature(), test_decode_token_rejects_tampered_token() (+3 more)

### Community 19 - "Community 19"
Cohesion: 0.12
Nodes (13): emit, props, api, CONVERSATION, HISTORY, CONVERSATIONS, ChatHistoryMessage, ChatOptions (+5 more)

### Community 20 - "Community 20"
Cohesion: 0.13
Nodes (9): RegisterRequest, test_login_lockout_constants(), test_redis_key_templates_interpolate(), test_register_request_accepts_valid_input(), test_register_request_rejects_bad_username(), test_register_request_rejects_oversized_password(), test_register_request_rejects_short_password(), test_router_wiring() (+1 more)

### Community 21 - "Community 21"
Cohesion: 0.13
Nodes (8): _request_id_app(), test_exception_custom_detail_is_kept(), test_exception_status_and_default_detail(), test_exceptions_are_app_exceptions(), test_request_id_is_unique_per_request(), test_request_id_sets_header_and_state(), test_request_id_writes_structured_access_log(), test_ttl_constants()

### Community 22 - "Community 22"
Cohesion: 0.11
Nodes (5): ChatRepository, _iso(), _json(), list_conversations(), load_conversation_messages()

### Community 23 - "Community 23"
Cohesion: 0.14
Nodes (16): NotebookFile, ACCEPTED_SUFFIXES, clearFeedback(), feedback, fileInputRef, files, filesStore, handleFile() (+8 more)

### Community 24 - "Community 24"
Cohesion: 0.13
Nodes (14): activeNotebookId, auth, backToNotebooks(), clearWorkspaceState(), openNotebook(), persistActiveNotebook(), app, auth (+6 more)

### Community 25 - "Community 25"
Cohesion: 0.10
Nodes (19): compilerOptions, esModuleInterop, isolatedModules, jsx, lib, module, moduleResolution, noEmit (+11 more)

### Community 26 - "Community 26"
Cohesion: 0.15
Nodes (9): hash_password(), _is_too_long(), verify_password(), test_hash_and_verify_password_roundtrip(), test_hash_password_is_salted(), test_hash_password_rejects_over_72_bytes(), test_verify_password_over_72_bytes_is_false(), test_verify_password_returns_false_for_malformed_hash() (+1 more)

### Community 27 - "Community 27"
Cohesion: 0.14
Nodes (4): _current_window(), _decode_sub(), _jwt_secret(), RateLimitMiddleware

### Community 28 - "Community 28"
Cohesion: 0.14
Nodes (8): Settings, _clean_env(), _settings(), test_db_echo_can_be_switched_on(), test_db_echo_defaults_to_false(), test_db_echo_reads_env_var(), test_engine_echo_follows_db_echo_not_app_env(), test_existing_env_file_still_loads_with_db_echo_absent()

### Community 29 - "Community 29"
Cohesion: 0.16
Nodes (9): _client(), handler(), _completion(), test_different_session_id_sends_different_header(), test_json_call_also_carries_session_header(), handler(), test_no_header_when_provider_does_not_need_one(), test_no_header_when_session_id_missing() (+1 more)

### Community 30 - "Community 30"
Cohesion: 0.18
Nodes (5): FakeSession, _install(), test_cancellation_rolls_back_and_closes(), test_error_path_rolls_back(), test_normal_path_commits()

### Community 32 - "Community 32"
Cohesion: 0.21
Nodes (6): lifespan(), main(), close_db(), init_db(), close_redis(), init_redis()

### Community 33 - "Community 33"
Cohesion: 0.24
Nodes (7): _ensure_default_notebook(), _hash_file(), migrate(), _migrate_document(), MigrationReport, _resolve_source_path(), _suffix()

### Community 34 - "Community 34"
Cohesion: 0.15
Nodes (16): dependencies, katex@^0.19.1, markdown-it@^14.0.0, pinia@^2.1.0, vue@^3.4.0, @vueuse/core@^10.0.0, KATEX_OPTIONS, katexPlugin() (+8 more)

### Community 35 - "Community 35"
Cohesion: 0.15
Nodes (10): axios@^1.7.0, API_ERROR_EVENT, ApiErrorBody, AUTH_ENDPOINTS, AUTH_LOGOUT_EVENT, http, normalizeError(), pickDetailMessage() (+2 more)

### Community 36 - "Community 36"
Cohesion: 0.20
Nodes (14): authHeaders(), dispatch(), ErrorBody, handleUnauthorized(), parseSseFrame(), readErrorResponse(), streamNotebookChat(), streamUrl() (+6 more)

### Community 37 - "Community 37"
Cohesion: 0.14
Nodes (6): create_refresh_token(), _create_token(), seconds_until_expiry(), test_create_refresh_token_roundtrip(), test_seconds_until_expiry_handles_missing_exp(), test_seconds_until_expiry_never_negative()

### Community 38 - "Community 38"
Cohesion: 0.18
Nodes (6): _error_response(), setup_exception_handlers(), generic_exception_handler(), http_exception_handler(), validation_exception_handler(), _trace_id()

### Community 39 - "Community 39"
Cohesion: 0.18
Nodes (3): FileService, _uuid_or_none(), make_services()

### Community 40 - "Community 40"
Cohesion: 0.19
Nodes (5): create_chat_client(), create_zhipu_client(), get_chat_client(), get_settings(), EmbeddingService

### Community 41 - "Community 41"
Cohesion: 0.18
Nodes (4): PreferenceManager, _read_cache(), _write_cache(), test_get_effective_config_also_hits_cache()

### Community 42 - "Community 42"
Cohesion: 0.22
Nodes (6): check(), main(), make_client(), sse_round(), start_server(), stop_server()

### Community 43 - "Community 43"
Cohesion: 0.24
Nodes (11): listConversations(), loadConversationMessages(), chatStore, conversationStorageKey(), createMessage(), isCancelled(), messageOf(), useChatStore (+3 more)

### Community 44 - "Community 44"
Cohesion: 0.14
Nodes (3): FakeRedis, client(), redis()

### Community 45 - "Community 45"
Cohesion: 0.26
Nodes (7): _key(), test_cache_hit_skips_db(), test_cache_miss_reads_db_and_fills_cache(), test_cache_write_failure_does_not_break_read(), test_corrupted_cache_is_a_miss_and_gets_repaired(), test_redis_down_falls_back_to_db(), test_save_invalidates_cache_and_next_get_reads_new_value()

### Community 46 - "Community 46"
Cohesion: 0.24
Nodes (4): PreferenceLearner, _state(), test_one_chat_turn_reads_user_preferences_once(), test_rule_hit_writes_then_agent_sees_fresh_value()

### Community 47 - "Community 47"
Cohesion: 0.19
Nodes (4): Handler, main(), _Msg, state()

### Community 48 - "Community 48"
Cohesion: 0.32
Nodes (10): check(), create_notebook(), db_exec(), _db_exec(), _db_rows(), db_scalar(), _fresh_engine(), main() (+2 more)

### Community 49 - "Community 49"
Cohesion: 0.17
Nodes (5): chunks(), test_chunk_indexes_are_sequential(), test_chunks_are_not_pathologically_small(), test_every_section_heading_survives_chunking(), test_no_paragraph_is_dropped()

### Community 50 - "Community 50"
Cohesion: 0.26
Nodes (8): deleteNotebookFile(), NotebookUploadResponse, ADR-0001, uploadNotebookFile(), useFilesStore, httpMock, filesApi, notebooksApi

### Community 51 - "Community 51"
Cohesion: 0.15
Nodes (7): auth, createInputRef, emit, isCreating, logout(), newTitle, notebooksStore

### Community 52 - "Community 52"
Cohesion: 0.18
Nodes (3): completion(), FakePreferenceManager, sse_body()

### Community 54 - "Community 54"
Cohesion: 0.22
Nodes (7): ChatSource, ConversationItem, ConversationListResponse, get_conversation_messages(), get_conversations(), MessageItem, MessageListResponse

### Community 55 - "Community 55"
Cohesion: 0.22
Nodes (8): resolve_rate_limit(), test_anonymous_api_is_limited_per_ip(), test_forged_token_falls_back_to_ip_limit(), test_logged_in_api_is_limited_per_user(), test_login_is_limited_per_ip(), test_login_route_ignores_valid_token(), test_malformed_authorization_header_falls_back_to_ip_limit(), _token()

### Community 57 - "Community 57"
Cohesion: 0.20
Nodes (5): _RecordingTool, test_execute_tools_advances_retry_counter(), test_execute_tools_keeps_going_when_one_tool_fails(), test_execute_tools_runs_concurrently(), _tool_state()

### Community 58 - "Community 58"
Cohesion: 0.18
Nodes (6): _error_app(), test_app_exception_envelope(), test_http_exception_envelope_and_headers(), test_unhandled_exception_returns_500_with_trace_id(), test_validation_error_envelope(), test_validation_error_with_value_error_ctx_is_json_serializable()

### Community 59 - "Community 59"
Cohesion: 0.18
Nodes (5): _rate_app(), test_anonymous_rate_limit_returns_429_after_30_per_minute(), test_login_rate_limit_returns_429_after_20_per_minute(), test_non_api_paths_are_not_rate_limited(), test_rate_limit_fails_open_when_redis_is_down()

### Community 60 - "Community 60"
Cohesion: 0.18
Nodes (4): chatStore, listRef, props, renderMarkdown()

### Community 61 - "Community 61"
Cohesion: 0.27
Nodes (4): done(), error(), sources(), token()

### Community 62 - "Community 62"
Cohesion: 0.20
Nodes (3): FakeResult, FakeSession, fake_get_session()

### Community 63 - "Community 63"
Cohesion: 0.27
Nodes (3): manager(), redis(), _Redis

### Community 64 - "Community 64"
Cohesion: 0.20
Nodes (8): chatStore, emit, files, notebooksStore, props, selectConversation(), summary, title

### Community 65 - "Community 65"
Cohesion: 0.36
Nodes (4): main(), drop_legacy_tables(), DropReport, main()

### Community 66 - "Community 66"
Cohesion: 0.22
Nodes (4): get_preference(), PreferenceUpdate, _require_self(), update_preference()

### Community 68 - "Community 68"
Cohesion: 0.22
Nodes (6): estimate_tokens(), select_recent(), test_estimate_tokens_counts_cjk_and_ascii_differently(), test_select_recent_keeps_everything_within_budget(), test_select_recent_keeps_floor_when_budget_is_tight(), test_single_huge_message_never_truncates_to_zero()

### Community 70 - "Community 70"
Cohesion: 0.22
Nodes (9): POSTGRES_DB, POSTGRES_PASSWORD, POSTGRES_USER, container_name, environment, image, ports, volumes (+1 more)

### Community 73 - "Community 73"
Cohesion: 0.25
Nodes (7): services, version, volumes, postgres_data, prometheus_data, redis_data, upload_data

### Community 74 - "Community 74"
Cohesion: 0.25
Nodes (8): build, container_name, ports, restart, volumes, context, dockerfile, api

### Community 75 - "Community 75"
Cohesion: 0.39
Nodes (6): closeMenu(), emit, menuRef, onDelete(), onRename(), props

### Community 78 - "Community 78"
Cohesion: 0.43
Nodes (3): clear(), client(), peek()

### Community 80 - "Community 80"
Cohesion: 0.29
Nodes (7): environment, APP_ENV, DATABASE_URL, LOG_LEVEL, REDIS_URL, SERVE_FRONTEND, ZHIPU_API_KEY

### Community 81 - "Community 81"
Cohesion: 0.29
Nodes (7): command, container_name, image, ports, profiles, volumes, prometheus

### Community 82 - "Community 82"
Cohesion: 0.33
Nodes (5): canSend, chatStore, draft, onKeydown(), submit()

### Community 84 - "Community 84"
Cohesion: 0.53
Nodes (6): interval, retries, test, timeout, healthcheck, healthcheck

### Community 85 - "Community 85"
Cohesion: 0.33
Nodes (4): ChatStreamHandlers, api, CONVERSATION, ChatSource

### Community 86 - "Community 86"
Cohesion: 0.40
Nodes (4): chatStore, options, PathOption, LearningPath

### Community 88 - "Community 88"
Cohesion: 0.40
Nodes (5): depends_on, postgres, redis, condition, condition

### Community 89 - "Community 89"
Cohesion: 0.40
Nodes (5): container_name, image, ports, volumes, redis

### Community 91 - "Community 91"
Cohesion: 0.50
Nodes (3): allowBuilds, esbuild, vue-demi

## Knowledge Gaps
- **6 isolated node(s):** `ADR-0001`, `ADR-0001`, `ADR-0001`, `ADR-0001`, `ADR-0001` (+1 more)
  These have ≤1 connection - possible missing edges. (Counts symbols only; 690 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **19 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `ChatClient` connect `Community 67` to `Community 1`, `Community 5`, `Community 40`, `Community 76`, `Community 47`, `Community 17`, `Community 52`, `Community 29`, `Community 31`?**
  _High betweenness centrality (0.032) - this node is a cross-community bridge._
- **Are the 9 inferred relationships involving `NotebookService` (e.g. with `list_conversations()` and `load_conversation_messages()`) actually correct?**
  _`NotebookService` has 9 INFERRED edges - model-reasoned connections that need verification._
- **What connects `ADR-0001`, `ADR-0001`, `ADR-0001` to the rest of the system?**
  _6 weakly-connected nodes found - possible missing edges._
- **Should `Community 0` be split into smaller, more focused modules?**
  _Cohesion score 0.06079207920792079 - nodes in this community are weakly interconnected._
- **Why does `NotebookService` connect `Community 31` to `Community 0`, `Community 5`, `Community 6`, `Community 39`, `Community 14`, `Community 15`, `Community 22`?**
  _High betweenness centrality (0.030) - this node is a cross-community bridge._
- **Are the 21 inferred relationships involving `db()` (e.g. with `test_conversation_checkpoints_table_is_gone_or_empty()` and `test_history_survives_restart_with_new_instances()`) actually correct?**
  _`db()` has 21 INFERRED edges - model-reasoned connections that need verification._
- **Should `Community 1` be split into smaller, more focused modules?**
  _Cohesion score 0.061621621621621624 - nodes in this community are weakly interconnected._