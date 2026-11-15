# Graph Report - course-learning-agent  (2026-11-15)

## Corpus Check
- cluster-only mode — file stats not available

## Summary
- 238 nodes · 464 edges · 18 communities (9 shown, 9 thin omitted)
- Extraction: 87% EXTRACTED · 13% INFERRED · 0% AMBIGUOUS · INFERRED: 60 edges (avg confidence: 0.89)
- Token cost: 0 input · 0 output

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
- Community 17

## God Nodes (most connected - your core abstractions)
1. `AgentState` - 17 edges
2. `DocumentIngestionService` - 14 edges
3. `ParsedDocument` - 12 edges
4. `PreferenceManager` - 12 edges
5. `build_graph()` - 12 edges
6. `PreferenceLearner` - 11 edges
7. `create_zhipu_client()` - 11 edges
8. `UserPreference` - 10 edges
9. `execute_tools()` - 9 edges
10. `BaseParser` - 8 edges

## Surprising Connections (you probably didn't know these)
- `execute_tools()` --uses--> `AgentState`  [INFERRED]
  backend/agent/nodes.py → backend/agent/state.py
- `chat()` --uses--> `AgentState`  [INFERRED]
  backend/api/chat.py → backend/agent/state.py
- `build_graph()` --indirect_call--> `execute_tools()`  [INFERRED]
  backend/agent/graph.py → backend/agent/nodes.py
- `DocxParser` --uses--> `ParsedDocument`  [INFERRED]
  backend/parsers/docx_parser.py → backend/parsers/base.py
- `DocumentIngestionService` --uses--> `ParsedDocument`  [INFERRED]
  backend/parsers/ingestion.py → backend/parsers/base.py

## Import Cycles
- None detected.

## Communities (18 total, 9 thin omitted)

### Community 0 - "Community 0"
Cohesion: 0.10
Nodes (9): BaseParser, ParsedChunk, ParsedDocument, DocxParser, EmbeddingService, DocumentIngestionService, PDFParser, Document (+1 more)

### Community 1 - "Community 1"
Cohesion: 0.11
Nodes (8): get_preference(), PreferenceUpdate, update_preference(), PreferenceLearner, PreferenceManager, UserPreference, ConversationCheckpoint, UserPreference

### Community 2 - "Community 2"
Cohesion: 0.07
Nodes (33): POSTGRES_DB, POSTGRES_PASSWORD, POSTGRES_USER, interval, retries, test, timeout, container_name (+25 more)

### Community 3 - "Community 3"
Cohesion: 0.13
Nodes (9): create_zhipu_client(), get_settings(), Settings, health(), lifespan(), close_db(), init_db(), close_redis() (+1 more)

### Community 4 - "Community 4"
Cohesion: 0.23
Nodes (13): build_graph(), route_by_path(), analyze_exam_points(), analyze_understanding_gaps(), compose_response(), extract_knowledge_points(), _llm_json(), _llm_text() (+5 more)

### Community 5 - "Community 5"
Cohesion: 0.11
Nodes (18): build, container_name, depends_on, environment, ports, volumes, context, dockerfile (+10 more)

### Community 6 - "Community 6"
Cohesion: 0.17
Nodes (5): chat(), ChatRequest, ChatResponse, upload_document(), UploadResponse

### Community 7 - "Community 7"
Cohesion: 0.26
Nodes (7): execute_tools(), analogy_generator(), _call_llm(), comparison_generator(), exam_point_analyzer(), knowledge_explainer(), quiz_generator()

### Community 9 - "Community 9"
Cohesion: 0.33
Nodes (3): get_resource(), main(), slow_operation()

## Knowledge Gaps
- **1 isolated node(s):** `backend`
  These have ≤1 connection - possible missing edges. (Counts symbols only; 97 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **9 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `DocumentIngestionService` connect `Community 0` to `Community 10`, `Community 4`, `Community 6`?**
  _High betweenness centrality (0.049) - this node is a cross-community bridge._
- **Are the 12 inferred relationships involving `AgentState` (e.g. with `build_graph()` and `route_by_path()`) actually correct?**
  _`AgentState` has 12 INFERRED edges - model-reasoned connections that need verification._
- **What connects `backend` to the rest of the system?**
  _1 weakly-connected nodes found - possible missing edges._
- **Should `Community 0` be split into smaller, more focused modules?**
  _Cohesion score 0.1048780487804878 - nodes in this community are weakly interconnected._
- **Why does `RedisCache` connect `Community 8` to `Community 3`?**
  _High betweenness centrality (0.037) - this node is a cross-community bridge._
- **Are the 6 inferred relationships involving `DocumentIngestionService` (e.g. with `ParsedDocument` and `DocxParser`) actually correct?**
  _`DocumentIngestionService` has 6 INFERRED edges - model-reasoned connections that need verification._
- **Should `Community 1` be split into smaller, more focused modules?**
  _Cohesion score 0.11229946524064172 - nodes in this community are weakly interconnected._