import client from './client'

export type ClaimDecision = 'pay' | 'partial_pay' | 'reject' | 'supplement' | 'investigate'

export interface StartAdjudicationResponse {
  adjudication_id: string
  review_id: string
  case_id: string
  status: string
  message: string
}

export interface PendingAdjudicationItem {
  adjudication_id: string
  case_id: string
  review_id: string
  case_no: string
  claim_type: string
  claim_amount?: number
  ai_amount?: number
  risk_count: number
  status: string
  created_at: string
}

export interface AdjudicationListItem {
  adjudication_id: string
  case_id: string
  review_id: string
  case_no: string
  claim_type: string
  status: 'processing' | 'pending_review' | 'published' | 'failed'
  decision?: ClaimDecision
  ai_amount?: number
  approved_amount?: number
  created_at: string
}

export interface PreReviewSummary {
  rule_score: number
  clause_score: number
  overall_score: number
  ai_decision: ClaimDecision
  ai_amount: number
  claimed_amount: number
  coverage_limit: number
  hard_block: boolean
  exclusion_hit: boolean
  coverage_confirmed: boolean
  failed_rules: string[]
  rationale: string[]
  review_recommendation?: string
  review_comment?: string
  risk_level?: string
}

export interface RiskFlag {
  level: 'high' | 'medium' | 'low'
  category?: string
  code?: string
  title?: string
  description: string
  suggestion?: string
  source?: string
}

export interface AdjudicationItem {
  item_type: 'rule' | 'clause' | 'amount'
  item_key: string
  item_desc: string
  ai_score: number
  ai_opinion: string
  ai_evidence: string
  final_score?: number
  reviewer_comment?: string
  needs_review: boolean
}

export interface AdjudicationDetail {
  adjudication_id: string
  case_id: string
  review_id: string
  case_no: string
  claim_type: string
  claim_amount?: number
  status: 'processing' | 'pending_review' | 'published' | 'failed'
  ai_amount?: number
  approved_amount?: number
  decision?: ClaimDecision
  error_msg?: string
  created_at: string
  updated_at: string
  pre_review_summary?: PreReviewSummary
  risk_flags?: RiskFlag[]
  final_result?: {
    decision?: ClaimDecision
    approved_amount?: number
    comment?: string
    ai_decision?: ClaimDecision
    ai_amount?: number
    overall_score?: number
    reviewed_by?: string
  }
  items?: AdjudicationItem[]
}

export interface ConfirmModification {
  item_type: string
  item_key: string
  final_score?: number
  comment?: string
}

export interface ConfirmRequest {
  action: 'approve' | 'modify'
  decision: ClaimDecision
  approved_amount: number
  modifications: ConfirmModification[]
  comment?: string
}

export const adjudicationsApi = {
  start: (reviewId: string, policyId?: string | null) =>
    client.post<StartAdjudicationResponse>('/adjudications', {
      review_id: reviewId,
      policy_id: policyId || null,
    }),

  listPending: () =>
    client.get<{ items: PendingAdjudicationItem[]; total: number }>('/adjudications/pending'),

  list: () =>
    client.get<{ items: AdjudicationListItem[]; total: number }>('/adjudications'),

  get: (adjudicationId: string) =>
    client.get<AdjudicationDetail>(`/adjudications/${adjudicationId}`),

  getByReview: (reviewId: string) =>
    client.get<AdjudicationDetail>(`/adjudications/by-review/${reviewId}`),

  confirm: (adjudicationId: string, data: ConfirmRequest) =>
    client.post<AdjudicationDetail>(`/adjudications/${adjudicationId}/confirm`, data),
}
