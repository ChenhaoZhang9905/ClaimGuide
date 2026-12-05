import client from './client'

export interface ClaimUploadResponse {
  review_id: string
  case_id: string
  status: string
  message: string
}

export interface DimensionScore {
  dimension: string
  score: number
  weight: number
  issues: string[]
  suggestions: string[]
}

export interface IssueItem {
  priority: 'high' | 'medium' | 'low'
  dimension: string
  description: string
  location: string
  suggestion: string
}

export interface ClaimReviewSummary {
  recommendation: 'pay' | 'partial_pay' | 'reject' | 'supplement' | 'investigate'
  suggested_amount: number
  risk_level: 'high' | 'medium' | 'low'
  key_findings: string[]
  next_actions: string[]
  overall_comment: string
}

export interface ClaimStructured {
  case_no?: string
  claimant_name?: string
  contact?: string
  policy?: {
    policy_no?: string
    product_name?: string
    insurance_type?: string
    insured_name?: string
    coverage_amount?: number
    deductible?: number
    effective_date?: string
    expiry_date?: string
  }
  claim_type?: string
  incident_date?: string
  report_date?: string
  incident_location?: string
  incident_description?: string
  injury_description?: string
  loss_items?: Array<{ item: string; claimed_amount: number; evidence?: string }>
  claimed_amount?: number
  documents?: Array<{ doc_type: string; doc_name: string; issued_date?: string; amount?: number; notes?: string }>
  missing_documents?: string[]
  special_notes?: string
}

export interface ReviewDetail {
  review_id: string
  case_id?: string
  case_no?: string
  claim_type?: string
  status: 'processing' | 'done' | 'failed'
  error_msg?: string
  weighted_score?: number
  dimension_scores?: DimensionScore[]
  issues?: IssueItem[]
  summary?: ClaimReviewSummary
  structured?: ClaimStructured
}

export interface ReviewListItem {
  review_id: string
  case_id?: string
  status: string
  case_no?: string
  claim_type?: string
  created_at: string
  weighted_score?: number
}

export interface ClaimCaseItem {
  case_id: string
  case_no: string
  claim_type: string
  policy_no?: string
  claim_amount?: number
  status: string
  incident_date?: string
  reported_at?: string
}

export interface PolicyItem {
  policy_id: string
  policy_no: string
  product_name: string
  insurance_type: string
  version: string
  effective_date?: string
  expiry_date?: string
}

export interface UploadOptions {
  case_id?: string
  claim_type: string
  policy_no?: string
  claim_amount?: number
}

export const claimsApi = {
  upload: (file: File, options: UploadOptions) => {
    const form = new FormData()
    form.append('file', file)
    form.append('claim_type', options.claim_type)
    if (options.case_id) form.append('case_id', options.case_id)
    if (options.policy_no) form.append('policy_no', options.policy_no)
    if (options.claim_amount !== undefined) form.append('claim_amount', String(options.claim_amount))
    return client.post<ClaimUploadResponse>('/claims/upload', form, {
      headers: { 'Content-Type': 'multipart/form-data' },
    })
  },

  createCase: (data: {
    claim_type: string
    policy_no?: string | null
    claim_amount?: number | null
    description?: string | null
  }) => client.post<{ case_id: string; case_no: string; status: string }>('/claims/cases', data),

  listCases: () =>
    client.get<{ items: ClaimCaseItem[]; total: number }>('/claims/cases'),

  getReview: (reviewId: string) =>
    client.get<ReviewDetail>(`/claims/reviews/${reviewId}`),

  listReviews: () =>
    client.get<{ items: ReviewListItem[]; total: number }>('/claims/reviews'),

  deleteReview: (reviewId: string) =>
    client.delete(`/claims/reviews/${reviewId}`),

  listPolicies: () =>
    client.get<{ items: PolicyItem[]; total: number }>('/claims/policies'),
}
