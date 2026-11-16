// Mirrors src/itops_agent/models.py (AgentAnswer and friends).

export type AnswerStatus =
  | "answered"
  | "needs_clarification"
  | "insufficient_evidence"
  | "refused"
  | "blocked"
  | "error";

export type DocType = "incident" | "problem" | "change" | "sop";

export interface KnowledgeDocument {
  chunk_id: string;
  parent_id: string;
  chunk_index: number;
  source_system: "ivanti" | "confluence" | "sharepoint";
  doc_type: DocType;
  record_id?: string | null;
  record_number?: string | null;
  title: string;
  body: string;
  summary?: string | null;
  url?: string | null;
  status?: string | null;
  priority?: string | null;
  service?: string | null;
  category?: string | null;
  owner_team?: string | null;
  known_error?: boolean | null;
  breadcrumb?: string | null;
  version?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  related_ids: string[];
}

export interface SearchHit {
  doc: KnowledgeDocument;
  score: number;
  relevance?: number | null;
  vector_score?: number | null;
  lexical_rank?: number | null;
  vector_rank?: number | null;
  matched_by: string[];
  stale: boolean;
}

export interface Citation {
  index: number;
  title: string;
  source: string;
  cited_text: string;
  doc_type?: DocType | null;
  record_id?: string | null;
  updated_at?: string | null;
}

export interface GroundingReport {
  citation_coverage: number;
  uncited_sentences: string[];
  unknown_record_ids: string[];
  passed: boolean;
  reasons: string[];
}

export interface AgentStep {
  agent: string;
  skill?: string | null;
  action: string;
  detail: string;
  results?: number | null;
  error: boolean;
}

export interface AgentAnswer {
  request_id: string;
  status: AnswerStatus;
  question: string;
  answer_markdown: string;
  citations: Citation[];
  sources: SearchHit[];
  confidence: "high" | "medium" | "low" | "none" | string;
  grounding?: GroundingReport | null;
  clarification_question?: string | null;
  clarification_options?: string[];
  warnings: string[];
  trace: AgentStep[];
  usage: Record<string, number>;
  latency_ms: Record<string, number>;
}

export interface HistoryItem {
  id: string;
  question: string;
  askedAt: string;
  answer?: AgentAnswer;
  error?: string;
}
