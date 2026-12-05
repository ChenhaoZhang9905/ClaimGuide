import client from './client'

export interface PipelineStartResponse {
  pipeline_id: string
  review_id: string
  case_id: string
  status: string
  current_step: string
  message: string
}

export interface PipelineDetail {
  pipeline_id: string
  status: 'running' | 'awaiting_review' | 'published' | 'failed'
  current_step: 'review' | 'adjudication' | 'done'
  case_no?: string | null
  review_id?: string | null
  case_id?: string | null
  adjudication_id?: string | null
  review: {
    status?: string | null
    weighted_score?: number | null
    recommendation?: string | null
    risk_level?: string | null
    issues_count?: number
  }
  adjudication: {
    status?: string | null
    decision?: string | null
    ai_amount?: number | null
    approved_amount?: number | null
  }
  error_msg?: string | null
  created_at?: string | null
  updated_at?: string | null
}

export const pipelinesApi = {
  start(file: File, data: { claim_type: string; policy_no?: string; claim_amount?: number }) {
    const form = new FormData()
    form.append('file', file)
    form.append('claim_type', data.claim_type)
    if (data.policy_no) form.append('policy_no', data.policy_no)
    if (data.claim_amount !== undefined) form.append('claim_amount', String(data.claim_amount))
    return client
      .post<PipelineStartResponse>('/pipelines/claim-process', form, {
        headers: { 'Content-Type': 'multipart/form-data' },
      })
      .then(r => r.data)
  },

  get(id: string) {
    return client.get<PipelineDetail>(`/pipelines/${id}`).then(r => r.data)
  },
}
