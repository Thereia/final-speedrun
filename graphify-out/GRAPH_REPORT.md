# Graph Report - final-speedrun  (2026-11-19)

## Corpus Check
- cluster-only mode — file stats not available

## Summary
- 2399 nodes · 5393 edges · 131 communities (108 shown, 23 thin omitted)
- Extraction: 93% EXTRACTED · 7% INFERRED · 0% AMBIGUOUS · INFERRED: 354 edges (avg confidence: 0.87)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `82dd7d26`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- review-user-lib.mjs
- headers_for
- test_account_settings.py
- review-user2-lib.mjs
- .text
- package.json
- api/index.ts
- stores/chat.ts
- api/chat.ts
- pathlib
- test_history_survives_restart_with_new_instances
- nodes.py
- test_chat_stream.py
- test_integration.py
- api/chat.py
- get_session
- review-tester2-lib.mjs
- chat_service.py
- dependencies.py
- cleanup_user
- vue
- test_infra.py
- ConversationList.vue
- AccountDialog.vue
- config.py
- test_auth.py
- ChatClient
- test_conversation_archive.py
- events.py
- get_redis
- test_notebooks_api.py
- rate_limit.py
- auth.py
- FakeRedis
- notebooks.py
- api/notebooks.ts
- test_agent_session_header.py
- FilePanel/index.vue
- MessageList.vue
- learning_tools.py
- hash_password
- decode_token
- conftest.py
- NotebookWorkspace.vue
- _error_app
- NotFoundException
- test_preference_cache.py
- review-tester2-04-authz-deep.mjs
- compilerOptions
- TextInputDialog.vue
- NotebooksHome.vue
- test_db_echo.py
- 001_notebooks.py
- FakeSession
- review-adversarial-03-concurrency.mjs
- pytest
- manager.py
- json
- review-tester2-03-upload-edges.mjs
- t10-server.mjs
- error_handler.py
- InMemoryChatRepository
- unique_user
- test_compose_memory.py
- review-adversarial-lib.mjs
- review-tester2-02-dedup-toggle.mjs
- ref_node_path
- ChatBox/index.vue
- asyncio
- main.py
- review-adversarial-01-api.mjs
- stores/files.ts
- ChatRepository
- _iso
- _rate_app
- review-adversarial-00-setup.mjs
- PreferenceLearner
- proof_session_header.py
- smoke_notebooks.py
- _PreferenceDB
- review-tester2-00-setup.mjs
- review-tester2-09-final-checks.mjs
- account-dialog.test.ts
- chat_test_utils.py
- review-adversarial-02-input.mjs
- review-adversarial-01b-files.mjs
- InputBar.vue
- update_preference
- select_recent
- FakePipeline
- postgres
- _Redis
- services
- api
- open-pdf.test.ts
- NotebookCard.vue
- ConfirmDialog.vue
- .ingest
- StubEmbedding
- _FakeRedis
- environment
- prometheus
- record
- confirm-dialog.test.ts
- file-panel.test.ts
- notebooks-home.test.ts
- ChangePasswordRequest
- 005_message_tools.py
- _drive_asgi
- healthcheck
- record
- LearningPathToggle/index.vue
- notebooks-app-flow.test.ts
- .save
- client
- depends_on
- redis
- RecordingGraph
- _Item
- allowBuilds
- backend

## God Nodes (most connected - your core abstractions)
1. `headers_for()` - 74 edges
2. `cleanup_user()` - 41 edges
3. `get_session()` - 38 edges
4. `useChatStore` - 37 edges
5. `vitest` - 36 edges
6. `NotebookService` - 35 edges
7. `make_db()` - 34 edges
8. `make_client()` - 32 edges
9. `unique_user()` - 30 edges
10. `vue` - 29 edges

## Surprising Connections (you probably didn't know these)
- `test_stream_rejects_missing_notebook()` --calls--> `headers_for()`  [INFERRED]
  backend/tests/test_chat_stream.py → backend/tests/conftest.py
- `useChatStore` --indirect_call--> `regenerate()`  [INFERRED]
  frontend/src/stores/chat.ts → frontend/src/components/ChatBox/MessageList.vue
- `useChatStore` --indirect_call--> `archiveConversation()`  [INFERRED]
  frontend/src/stores/chat.ts → frontend/src/views/NotebookWorkspace.vue
- `useChatStore` --indirect_call--> `pinConversation()`  [INFERRED]
  frontend/src/stores/chat.ts → frontend/src/views/NotebookWorkspace.vue
- `useChatStore` --indirect_call--> `removeConversation()`  [INFERRED]
  frontend/src/stores/chat.ts → frontend/src/views/NotebookWorkspace.vue

## Import Cycles
- None detected.

## Communities (131 total, 23 thin omitted)

### Community 0 - "review-user-lib.mjs"
Cohesion: 0.07
Nodes (49): marks, T, notes, passInput, submit, tSubmit, userInput, modalInput (+41 more)

### Community 1 - "headers_for"
Cohesion: 0.05
Nodes (33): ExplodingGraph, list_ids(), new_conversation(), headers_for(), test_assistant_message_persists_selected_tools(), test_assistant_message_persists_stages(), test_conversation_can_be_renamed(), test_conversation_list_is_scoped_and_counted() (+25 more)

### Community 2 - "test_account_settings.py"
Cohesion: 0.09
Nodes (34): get_settings(), AccountService, Chunk, Conversation, DocumentFile, Message, Notebook, NotebookFile (+26 more)

### Community 3 - "review-user2-lib.mjs"
Cohesion: 0.08
Nodes (31): t, timings, out, FIXTURE, out, out, out, out (+23 more)

### Community 4 - ".text"
Cohesion: 0.07
Nodes (9): NotebookService, test_conversation_checkpoints_table_is_gone_or_empty(), test_conversation_pin_and_rename_in_real_db(), test_delete_conversation_removes_messages_in_real_db(), test_migration_006_conversation_pin_is_idempotent(), test_migrations_are_rerunnable_after_legacy_tables_are_dropped(), test_retrieval_only_hits_current_notebook(), test_write_turn_orders_messages_and_reuses_conversation_in_real_db() (+1 more)

### Community 5 - "package.json"
Cohesion: 0.06
Nodes (43): dependencies, axios@^1.7.0, katex@^0.19.1, markdown-it@^14.0.0, pinia@^2.1.0, vue@^3.4.0, @vueuse/core@^10.0.0, devDependencies (+35 more)

### Community 6 - "api/index.ts"
Cohesion: 0.06
Nodes (30): API_ERROR_EVENT, ApiErrorBody, AUTH_ENDPOINTS, AUTH_LOGOUT_EVENT, axios, AxiosRequestConfig, clearStoredAuth(), handleAuthFailure() (+22 more)

### Community 7 - "stores/chat.ts"
Cohesion: 0.10
Nodes (27): listConversations(), loadConversationMessages(), conversationStorageKey(), createMessage(), isCancelled(), messageOf(), sortConversations(), statusOf() (+19 more)

### Community 8 - "api/chat.ts"
Cohesion: 0.08
Nodes (31): authHeaders(), ChatStreamHandlers, deleteConversation(), dispatch(), ErrorBody, openStream(), parseSseFrame(), readErrorResponse() (+23 more)

### Community 9 - "pathlib"
Cohesion: 0.08
Nodes (10): BaseParser, ParsedChunk, ParsedDocument, DocxParser, PDFParser, chunks(), test_chunk_indexes_are_sequential(), test_chunks_are_not_pathologically_small() (+2 more)

### Community 10 - "test_history_survives_restart_with_new_instances"
Cohesion: 0.10
Nodes (13): deps(), Deps, FakeIngestion, FakeLearner, FakeLLM, FakeNotebookService, install_agent_deps(), install_api_deps() (+5 more)

### Community 11 - "nodes.py"
Cohesion: 0.15
Nodes (16): stage(), build_graph(), route_by_path(), _analysis_summary(), analyze_exam_points(), analyze_understanding_gaps(), compose_response(), _emit() (+8 more)

### Community 12 - "test_chat_stream.py"
Cohesion: 0.08
Nodes (20): parse_sse(), _FailingGraph, _RecordingTool, _seed_sources(), test_chat_request_contract_has_no_user_id_or_document_ids(), test_conversation_from_another_notebook_is_404(), test_done_frame_carries_conversation_id(), test_execute_tools_advances_retry_counter() (+12 more)

### Community 13 - "test_integration.py"
Cohesion: 0.07
Nodes (18): client(), _FakeGraph, _FakeManager, _headers(), manager(), redis(), test_blacklisted_access_token_is_rejected(), test_chat_does_not_touch_session_owner_cache() (+10 more)

### Community 14 - "api/chat.py"
Cohesion: 0.09
Nodes (18): chat(), chat_stream(), ChatResponse, ChatSource, ConversationItem, ConversationListResponse, ConversationUpdate, _frame() (+10 more)

### Community 15 - "get_session"
Cohesion: 0.12
Nodes (11): ValidationError, down(), main(), up(), down(), main(), up(), down() (+3 more)

### Community 16 - "review-tester2-lib.mjs"
Cohesion: 0.15
Nodes (23): state, state, state, state, storageState, VIEWPORTS, alphaPath, fixPath (+15 more)

### Community 17 - "chat_service.py"
Cohesion: 0.10
Nodes (16): ChatResult, ChatTurn, _history_messages(), _initial_state(), _json(), prepare(), PreparedTurn, _regenerate_context() (+8 more)

### Community 18 - "dependencies.py"
Cohesion: 0.09
Nodes (10): FileEnabledUpdate, remove_file_from_notebook(), set_file_enabled(), upload_file_to_notebook(), UploadFileResponse, check_account_state(), get_current_claims(), get_current_user() (+2 more)

### Community 19 - "cleanup_user"
Cohesion: 0.17
Nodes (16): FileIngestionService, cleanup_user(), docx_bytes(), execute(), fetch_scalar(), make_client(), _create_notebook(), test_dedup_is_scoped_per_user() (+8 more)

### Community 20 - "vue"
Cohesion: 0.09
Nodes (22): AUTH_TOKEN_REFRESHED_EVENT, activeNotebookId, auth, backToNotebooks(), clearWorkspaceState(), openNotebook(), persistActiveNotebook(), app (+14 more)

### Community 21 - "test_infra.py"
Cohesion: 0.10
Nodes (16): resolve_rate_limit(), _request_id_app(), test_anonymous_api_is_limited_per_ip(), test_exception_custom_detail_is_kept(), test_exception_status_and_default_detail(), test_exceptions_are_app_exceptions(), test_forged_token_falls_back_to_ip_limit(), test_logged_in_api_is_limited_per_user() (+8 more)

### Community 22 - "ConversationList.vue"
Cohesion: 0.11
Nodes (25): archivedConversations, archivedOpen, cancelDelete(), cancelRename(), closeRow(), commitRename(), confirmCancelRef, confirmDelete() (+17 more)

### Community 23 - "AccountDialog.vue"
Cohesion: 0.08
Nodes (23): auth, canDelete, canSubmitPassword, confirmMismatch, confirmPassword, deletePassword, emit, errorMessage (+15 more)

### Community 24 - "config.py"
Cohesion: 0.10
Nodes (7): create_chat_client(), create_zhipu_client(), _make_http_client(), EmbeddingService, clear(), client(), peek()

### Community 25 - "test_auth.py"
Cohesion: 0.09
Nodes (12): RegisterRequest, FakeResult, FakeSession, fake_get_session(), test_login_lockout_constants(), test_redis_key_templates_interpolate(), test_register_request_accepts_valid_input(), test_register_request_rejects_bad_username() (+4 more)

### Community 26 - "ChatClient"
Cohesion: 0.11
Nodes (10): ChatClient, _client(), handler(), _completion(), test_different_session_id_sends_different_header(), test_json_call_also_carries_session_header(), handler(), test_no_header_when_provider_does_not_need_one() (+2 more)

### Community 27 - "test_conversation_archive.py"
Cohesion: 0.22
Nodes (15): requires_db(), user(), _archived_at(), _conversation(), _env(), _list(), _notebook(), _patch() (+7 more)

### Community 28 - "events.py"
Cohesion: 0.10
Nodes (8): done(), error(), sources(), token(), RedisCache, test_sources_carry_file_id_and_page_number(), test_sources_keep_page_number_none_for_docx(), test_sources_tolerate_legacy_rows_without_new_fields()

### Community 29 - "get_redis"
Cohesion: 0.13
Nodes (15): change_password(), delete_account(), DeleteAccountRequest, _issue_tokens(), logout(), refresh_access_token(), RefreshRequest, register() (+7 more)

### Community 30 - "test_notebooks_api.py"
Cohesion: 0.18
Nodes (16): make_db(), fetch_all(), _create_notebook(), _drop_legacy_tables(), _load_migration(), _seed_old_document(), test_delete_file_endpoint_removes_last_reference(), test_delete_file_not_in_notebook_returns_404() (+8 more)

### Community 31 - "rate_limit.py"
Cohesion: 0.11
Nodes (6): _current_window(), is_exempt_path(), _jwt_secret(), RateLimitMiddleware, RequestIDMiddleware, test_health_check_exemption_tolerates_trailing_slash()

### Community 32 - "auth.py"
Cohesion: 0.11
Nodes (7): _blacklist_token(), create_refresh_token(), _create_token(), seconds_until_expiry(), test_create_refresh_token_roundtrip(), test_seconds_until_expiry_handles_missing_exp(), test_seconds_until_expiry_never_negative()

### Community 33 - "FakeRedis"
Cohesion: 0.14
Nodes (10): login(), LoginRequest, FakeRedis, FakeUser, _patch(), test_login_rejects_inactive_user(), test_login_rejects_unknown_user_and_counts_failure(), test_login_returns_429_when_locked_out() (+2 more)

### Community 34 - "notebooks.py"
Cohesion: 0.13
Nodes (14): get_file_raw(), create_notebook(), delete_notebook(), get_notebook(), list_notebooks(), NotebookCreateRequest, NotebookDetail, NotebookFileItem (+6 more)

### Community 35 - "api/notebooks.ts"
Cohesion: 0.17
Nodes (15): createNotebook(), CreateNotebookResponse, deleteNotebook(), getNotebook(), listNotebooks(), ListNotebooksResponse, NotebookDetail, NotebookSummary (+7 more)

### Community 36 - "test_agent_session_header.py"
Cohesion: 0.14
Nodes (12): _completion(), _install_client(), handler(), _Msg, _reply(), _sse_body(), _state(), test_compose_response_uses_openai_message_roles() (+4 more)

### Community 37 - "FilePanel/index.vue"
Cohesion: 0.11
Nodes (15): NotebookFile, clearQueueTimer(), deleteMessage, fileInputRef, files, filesStore, handleFiles(), isDragging (+7 more)

### Community 38 - "MessageList.vue"
Cohesion: 0.11
Nodes (14): chatStore, clearCopyTimer(), copiedMessageId, copyMessage(), failedMessageId, isLastMessage(), listRef, regenerate() (+6 more)

### Community 39 - "learning_tools.py"
Cohesion: 0.16
Nodes (8): _tool_call(), analogy_generator(), _call_llm(), comparison_generator(), exam_point_analyzer(), knowledge_explainer(), quiz_generator(), tool_session()

### Community 40 - "hash_password"
Cohesion: 0.14
Nodes (10): _verify_against_dummy(), hash_password(), _is_too_long(), verify_password(), test_hash_and_verify_password_roundtrip(), test_hash_password_is_salted(), test_hash_password_rejects_over_72_bytes(), test_verify_password_over_72_bytes_is_false() (+2 more)

### Community 41 - "decode_token"
Cohesion: 0.12
Nodes (11): create_access_token(), decode_token(), test_create_access_token_expiry_window(), test_create_access_token_roundtrip(), test_create_access_token_unique_jti(), test_decode_token_rejects_expired_token(), test_decode_token_rejects_foreign_signature(), test_decode_token_rejects_tampered_token() (+3 more)

### Community 42 - "conftest.py"
Cohesion: 0.11
Nodes (4): api_client(), db(), fake_redis(), FakeRedis

### Community 43 - "NotebookWorkspace.vue"
Cohesion: 0.10
Nodes (16): api, chatApi, CONVERSATION, filesApi, archiveConversation(), chatStore, emit, files (+8 more)

### Community 44 - "_error_app"
Cohesion: 0.11
Nodes (10): AppException, AuthException, PermissionException, _error_app(), app_error(), test_app_exception_envelope(), test_http_exception_envelope_and_headers(), test_unhandled_exception_returns_500_with_trace_id() (+2 more)

### Community 45 - "NotFoundException"
Cohesion: 0.16
Nodes (3): NotFoundException, FileService, _uuid_or_none()

### Community 46 - "test_preference_cache.py"
Cohesion: 0.19
Nodes (9): _key(), test_cache_hit_skips_db(), test_cache_miss_reads_db_and_fills_cache(), test_cache_write_failure_does_not_break_read(), test_corrupted_cache_is_a_miss_and_gets_repaired(), test_get_effective_config_also_hits_cache(), test_redis_down_falls_back_to_db(), test_save_invalidates_cache_and_next_get_reads_new_value() (+1 more)

### Community 47 - "review-tester2-04-authz-deep.mjs"
Cohesion: 0.14
Nodes (18): bFileIntact, cases, state, sourcesOf(), alphaContent, alphaFile, alphaStill, dedupeStillListed (+10 more)

### Community 48 - "compilerOptions"
Cohesion: 0.10
Nodes (19): compilerOptions, esModuleInterop, isolatedModules, jsx, lib, module, moduleResolution, noEmit (+11 more)

### Community 49 - "TextInputDialog.vue"
Cohesion: 0.13
Nodes (12): canConfirm, emit, inputRef, onCancel(), onConfirm(), props, value, button() (+4 more)

### Community 50 - "NotebooksHome.vue"
Cohesion: 0.11
Nodes (12): auth, createInputRef, deleteMessage, deleteTarget, emit, isAccountOpen, isCreating, logout() (+4 more)

### Community 51 - "test_db_echo.py"
Cohesion: 0.14
Nodes (8): Settings, _clean_env(), _settings(), test_db_echo_can_be_switched_on(), test_db_echo_defaults_to_false(), test_db_echo_reads_env_var(), test_engine_echo_follows_db_echo_not_app_env(), test_existing_env_file_still_loads_with_db_echo_absent()

### Community 52 - "001_notebooks.py"
Cohesion: 0.23
Nodes (8): _ensure_default_notebook(), _hash_file(), main(), migrate(), _migrate_document(), MigrationReport, _resolve_source_path(), _suffix()

### Community 53 - "FakeSession"
Cohesion: 0.18
Nodes (5): FakeSession, _install(), test_cancellation_rolls_back_and_closes(), test_error_path_rolls_back(), test_normal_path_commits()

### Community 54 - "review-adversarial-03-concurrency.mjs"
Cohesion: 0.15
Nodes (12): goHome(), openWorkspace(), pages, results, state, waitAnswer(), goHome(), openNotebook() (+4 more)

### Community 55 - "pytest"
Cohesion: 0.17
Nodes (7): ChatRequest, api_client(), test_corrupt_file_gives_readable_error(), test_empty_message_is_rejected_by_schema(), test_normal_message_passes_schema(), test_oversized_filename_is_rejected_not_500(), test_oversized_message_is_rejected_by_schema()

### Community 56 - "manager.py"
Cohesion: 0.18
Nodes (5): get_chat_client(), PreferenceManager, _read_cache(), _write_cache(), UserPreference

### Community 57 - "json"
Cohesion: 0.21
Nodes (7): _decode_sub(), check(), main(), make_client(), sse_round(), start_server(), stop_server()

### Community 58 - "review-tester2-03-upload-edges.mjs"
Cohesion: 0.19
Nodes (13): beforeStore, caseUpload(), escaped, FIX, listStore(), state, FIX, listStore() (+5 more)

### Community 59 - "t10-server.mjs"
Cohesion: 0.13
Nodes (12): conversations, DIST, files, frame(), messagesByConversation, MIME, ADR-0001, NOTEBOOK (+4 more)

### Community 60 - "error_handler.py"
Cohesion: 0.18
Nodes (6): _error_response(), setup_exception_handlers(), generic_exception_handler(), http_exception_handler(), validation_exception_handler(), _trace_id()

### Community 62 - "unique_user"
Cohesion: 0.36
Nodes (10): unique_user(), _create_notebook(), _raw(), test_raw_download_of_file_outside_notebook_is_404(), test_raw_download_of_foreign_notebook_is_403(), test_raw_download_rejects_path_outside_file_store(), test_raw_download_requires_login(), test_raw_download_returns_original_bytes() (+2 more)

### Community 63 - "test_compose_memory.py"
Cohesion: 0.18
Nodes (7): _chunk(), _install_streaming_llm(), handler(), _state(), test_compose_appends_assistant_message_to_state(), test_empty_answer_does_not_append_message(), test_second_turn_sees_previous_assistant_answer()

### Community 64 - "review-adversarial-lib.mjs"
Cohesion: 0.21
Nodes (13): call(), createNotebook(), describe(), login(), parseSseChunk(), readStream(), refresh(), register() (+5 more)

### Community 65 - "review-tester2-02-dedup-toggle.mjs"
Cohesion: 0.12
Nodes (14): beforeFile, f1, f2, fx, hitA1, hitA2, hitA2After, offFile (+6 more)

### Community 66 - "ref_node_path"
Cohesion: 0.15
Nodes (8): flow, results, t0, observeStreaming(), readState(), results, shot(), t0

### Community 67 - "ChatBox/index.vue"
Cohesion: 0.27
Nodes (13): canExport, chatStore, exportConversation(), buildConversationMarkdown(), conversationTitle(), downloadMarkdown(), exportFileName(), FALLBACK_TITLE (+5 more)

### Community 68 - "asyncio"
Cohesion: 0.18
Nodes (6): drop_legacy_tables(), DropReport, main(), down(), main(), up()

### Community 69 - "main.py"
Cohesion: 0.21
Nodes (7): lifespan(), main(), sweep_orphan_files(), close_db(), init_db(), close_redis(), init_redis()

### Community 70 - "review-adversarial-01-api.mjs"
Cohesion: 0.15
Nodes (13): authCases, confirmed, envFailures, FIX, health(), judge(), put(), req() (+5 more)

### Community 71 - "stores/files.ts"
Cohesion: 0.22
Nodes (12): deleteNotebookFile(), NotebookUploadResponse, setNotebookFileEnabled(), ADR-0001, uploadNotebookFile(), ACCEPTED_SUFFIXES, PPT_SUFFIXES, suffixOf() (+4 more)

### Community 72 - "ChatRepository"
Cohesion: 0.14
Nodes (5): remove_conversation(), ChatRepository, delete_conversation(), _normalize_conversation_title(), update_conversation()

### Community 73 - "_iso"
Cohesion: 0.19
Nodes (5): _iso(), test_aware_datetime_is_preserved(), test_naive_utc_gets_timezone_marker(), test_none_stays_none(), test_serialized_value_round_trips_to_same_instant()

### Community 74 - "_rate_app"
Cohesion: 0.14
Nodes (6): _rate_app(), test_anonymous_rate_limit_returns_429_after_30_per_minute(), test_health_check_is_exempt_from_rate_limit(), test_login_rate_limit_returns_429_after_20_per_minute(), test_non_api_paths_are_not_rate_limited(), test_rate_limit_fails_open_when_redis_is_down()

### Community 75 - "review-adversarial-00-setup.mjs"
Cohesion: 0.18
Nodes (12): doneFrame, stamp, state, FIX, goHome(), openWorkspace(), results, state (+4 more)

### Community 76 - "PreferenceLearner"
Cohesion: 0.24
Nodes (4): PreferenceLearner, _state(), test_one_chat_turn_reads_user_preferences_once(), test_rule_hit_writes_then_agent_sees_fresh_value()

### Community 78 - "proof_session_header.py"
Cohesion: 0.19
Nodes (4): Handler, main(), _Msg, state()

### Community 79 - "smoke_notebooks.py"
Cohesion: 0.32
Nodes (10): check(), create_notebook(), db_exec(), _db_exec(), _db_rows(), db_scalar(), _fresh_engine(), main() (+2 more)

### Community 80 - "_PreferenceDB"
Cohesion: 0.18
Nodes (3): db(), manager(), _PreferenceDB

### Community 81 - "review-tester2-00-setup.mjs"
Cohesion: 0.21
Nodes (10): FIX, mk(), state, ts, API, call(), createNotebook(), DATA_DIR (+2 more)

### Community 82 - "review-tester2-09-final-checks.mjs"
Cohesion: 0.17
Nodes (11): aIds, f1, f2, ids, leaked, orphanCandidates, orphanEvidence, realOrphans (+3 more)

### Community 83 - "account-dialog.test.ts"
Cohesion: 0.23
Nodes (7): api, bySelector(), deleteButton(), DialogProps, field(), passwordButton(), type()

### Community 84 - "chat_test_utils.py"
Cohesion: 0.20
Nodes (3): completion(), FakePreferenceManager, sse_body()

### Community 85 - "review-adversarial-02-input.mjs"
Cohesion: 0.20
Nodes (6): cancelBtn(), cancelQuietly(), chatRequests, results, state, BASE

### Community 86 - "review-adversarial-01b-files.mjs"
Cohesion: 0.22
Nodes (7): cases, FIX, listFiles(), req(), results, state, DATA_DIR

### Community 87 - "InputBar.vue"
Cohesion: 0.22
Nodes (7): canSend, chatStore, draft, isTouch, onKeydown(), placeholder, submit()

### Community 88 - "update_preference"
Cohesion: 0.22
Nodes (4): get_preference(), PreferenceUpdate, _require_self(), update_preference()

### Community 89 - "select_recent"
Cohesion: 0.22
Nodes (6): estimate_tokens(), select_recent(), test_estimate_tokens_counts_cjk_and_ascii_differently(), test_select_recent_keeps_everything_within_budget(), test_select_recent_keeps_floor_when_budget_is_tight(), test_single_huge_message_never_truncates_to_zero()

### Community 91 - "postgres"
Cohesion: 0.22
Nodes (9): POSTGRES_DB, POSTGRES_PASSWORD, POSTGRES_USER, container_name, environment, image, ports, volumes (+1 more)

### Community 93 - "services"
Cohesion: 0.25
Nodes (7): services, version, volumes, postgres_data, prometheus_data, redis_data, upload_data

### Community 94 - "api"
Cohesion: 0.25
Nodes (8): build, container_name, ports, restart, volumes, context, dockerfile, api

### Community 95 - "open-pdf.test.ts"
Cohesion: 0.36
Nodes (5): downloadFileBlob(), normalizePage(), openPdfAt(), filesApi, PDF_BLOB

### Community 96 - "NotebookCard.vue"
Cohesion: 0.39
Nodes (6): closeMenu(), emit, menuRef, onDelete(), onRename(), props

### Community 97 - "ConfirmDialog.vue"
Cohesion: 0.32
Nodes (5): cancelButtonRef, emit, onCancel(), onConfirm(), props

### Community 101 - "environment"
Cohesion: 0.29
Nodes (7): environment, APP_ENV, DATABASE_URL, LOG_LEVEL, REDIS_URL, SERVE_FRONTEND, ZHIPU_API_KEY

### Community 102 - "prometheus"
Cohesion: 0.29
Nodes (7): command, container_name, image, ports, profiles, volumes, prometheus

### Community 103 - "record"
Cohesion: 0.33
Nodes (6): cleanupUser(), fixDir, orphans, removed, state, record()

### Community 104 - "confirm-dialog.test.ts"
Cohesion: 0.33
Nodes (3): button(), bySelector(), DialogProps

### Community 105 - "file-panel.test.ts"
Cohesion: 0.29
Nodes (3): filesApi, mountPanel(), notebooksApi

### Community 106 - "notebooks-home.test.ts"
Cohesion: 0.38
Nodes (4): api, bySelector(), clickDialogButton(), dialogButton()

### Community 108 - "005_message_tools.py"
Cohesion: 0.40
Nodes (3): down(), main(), up()

### Community 110 - "healthcheck"
Cohesion: 0.53
Nodes (6): interval, retries, test, timeout, healthcheck, healthcheck

### Community 111 - "record"
Cohesion: 0.33
Nodes (6): put(), put(), put(), put(), put(), record()

### Community 112 - "LearningPathToggle/index.vue"
Cohesion: 0.40
Nodes (4): chatStore, options, PathOption, LearningPath

### Community 113 - "notebooks-app-flow.test.ts"
Cohesion: 0.33
Nodes (4): api, chatApi, CONVERSATION, NOTEBOOK

### Community 116 - "depends_on"
Cohesion: 0.40
Nodes (5): depends_on, postgres, redis, condition, condition

### Community 117 - "redis"
Cohesion: 0.40
Nodes (5): container_name, image, ports, volumes, redis

### Community 121 - "allowBuilds"
Cohesion: 0.50
Nodes (3): allowBuilds, esbuild, vue-demi

## Knowledge Gaps
- **6 isolated node(s):** `backend`, `ADR-0001`, `ADR-0001`, `ADR-0001`, `ADR-0001` (+1 more)
  These have ≤1 connection - possible missing edges. (Counts symbols only; 1112 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **23 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `playwright` connect `review-user2-lib.mjs` to `review-adversarial-lib.mjs`, `review-user-lib.mjs`, `ref_node_path`, `package.json`, `review-tester2-lib.mjs`?**
  _High betweenness centrality (0.068) - this node is a cross-community bridge._
- **Are the 68 inferred relationships involving `headers_for()` (e.g. with `list_ids()` and `new_conversation()`) actually correct?**
  _`headers_for()` has 68 INFERRED edges - model-reasoned connections that need verification._
- **What connects `backend`, `ADR-0001`, `ADR-0001` to the rest of the system?**
  _6 weakly-connected nodes found - possible missing edges._
- **Should `review-user-lib.mjs` be split into smaller, more focused modules?**
  _Cohesion score 0.07122736418511066 - nodes in this community are weakly interconnected._
- **Why does `vue` connect `vue` to `package.json`, `stores/chat.ts`, `ConversationList.vue`, `AccountDialog.vue`, `api/notebooks.ts`, `FilePanel/index.vue`, `MessageList.vue`, `NotebookWorkspace.vue`, `TextInputDialog.vue`, `NotebooksHome.vue`, `ChatBox/index.vue`, `stores/files.ts`, `account-dialog.test.ts`, `InputBar.vue`, `NotebookCard.vue`, `ConfirmDialog.vue`, `confirm-dialog.test.ts`, `file-panel.test.ts`, `notebooks-home.test.ts`?**
  _High betweenness centrality (0.046) - this node is a cross-community bridge._
- **Are the 6 inferred relationships involving `useChatStore` (e.g. with `regenerate()` and `archiveConversation()`) actually correct?**
  _`useChatStore` has 6 INFERRED edges - model-reasoned connections that need verification._
- **Should `headers_for` be split into smaller, more focused modules?**
  _Cohesion score 0.04794210764360018 - nodes in this community are weakly interconnected._