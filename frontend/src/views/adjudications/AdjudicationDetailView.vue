<template>
  <div class="adjudication-detail">
    <el-page-header @back="router.push('/adjudications')" title="返回" content="核赔单详情" />

    <div v-if="loading" class="loading-state">
      <el-skeleton :rows="8" animated />
    </div>

    <template v-else-if="detail">
      <el-alert
        :title="statusTitle"
        :type="statusAlertType"
        :closable="false"
        style="margin: 16px 0"
      />

      <el-card style="margin-bottom: 16px">
        <el-descriptions :column="4" border size="small">
          <el-descriptions-item label="案件号">{{ detail.case_no }}</el-descriptions-item>
          <el-descriptions-item label="险种">{{ claimTypeLabel(detail.claim_type) }}</el-descriptions-item>
          <el-descriptions-item label="索赔金额">{{ detail.claim_amount ?? '—' }} 元</el-descriptions-item>
          <el-descriptions-item label="当前状态">
            <el-tag :type="statusType(detail.status)" size="small">
              {{ STATUS_LABELS[detail.status] ?? detail.status }}
            </el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="AI 建议金额">{{ detail.ai_amount ?? '—' }} 元</el-descriptions-item>
          <el-descriptions-item label="核定金额">
            <b v-if="detail.approved_amount !== undefined && detail.approved_amount !== null" style="color: #1d4ed8">
              {{ detail.approved_amount }} 元
            </b>
            <span v-else>—</span>
          </el-descriptions-item>
          <el-descriptions-item label="核赔结论">
            <el-tag v-if="detail.decision" :type="DECISION_TAG_TYPES[detail.decision] ?? 'info'" size="small">
              {{ DECISION_LABELS[detail.decision] ?? detail.decision }}
            </el-tag>
            <span v-else>—</span>
          </el-descriptions-item>
          <el-descriptions-item label="生成时间">{{ detail.created_at }}</el-descriptions-item>
        </el-descriptions>
      </el-card>

      <template v-if="auth.isStaff && detail.pre_review_summary">
        <el-row :gutter="16" style="margin-bottom: 16px">
          <el-col :span="6">
            <el-card class="score-card">
              <div class="score-num">{{ detail.pre_review_summary.overall_score }}</div>
              <div class="score-label">预审综合分</div>
            </el-card>
          </el-col>
          <el-col :span="6">
            <el-card class="score-card">
              <div class="score-num small">{{ detail.pre_review_summary.rule_score }}</div>
              <div class="score-label">规则轨</div>
            </el-card>
          </el-col>
          <el-col :span="6">
            <el-card class="score-card">
              <div class="score-num small">{{ detail.pre_review_summary.clause_score }}</div>
              <div class="score-label">条款匹配轨</div>
            </el-card>
          </el-col>
          <el-col :span="6">
            <el-card class="score-card">
              <div class="score-num small">{{ detail.pre_review_summary.ai_amount }}</div>
              <div class="score-label">金额核算轨（元）</div>
            </el-card>
          </el-col>
        </el-row>

        <el-card style="margin-bottom: 16px">
          <template #header>AI 预审结论</template>
          <div class="pre-decision-row">
            <el-tag :type="DECISION_TAG_TYPES[detail.pre_review_summary.ai_decision] ?? 'info'" size="large">
              {{ DECISION_LABELS[detail.pre_review_summary.ai_decision] ?? detail.pre_review_summary.ai_decision }}
            </el-tag>
            <span class="pre-amount">
              建议赔付 <b>{{ detail.pre_review_summary.ai_amount }}</b> 元
              / 保额 {{ detail.pre_review_summary.coverage_limit }} 元
            </span>
          </div>
          <ul class="rationale-list">
            <li v-for="(r, i) in detail.pre_review_summary.rationale" :key="i">{{ r }}</li>
          </ul>
          <div v-if="detail.pre_review_summary.review_comment" class="review-comment">
            <b>初审意见：</b>{{ detail.pre_review_summary.review_comment }}
          </div>
        </el-card>

        <el-card v-if="detail.risk_flags?.length" style="margin-bottom: 16px">
          <template #header>风险标记</template>
          <div class="risk-list">
            <div v-for="(flag, i) in detail.risk_flags" :key="i" class="risk-item">
              <el-tag :type="riskType(flag.level)" size="small">{{ riskLabel(flag.level) }}</el-tag>
              <div class="risk-body">
                <div class="risk-title">{{ flag.title || flag.category || flag.code || '风险提示' }}</div>
                <div class="risk-desc">{{ flag.description }}</div>
                <div v-if="flag.suggestion" class="risk-suggestion">建议：{{ flag.suggestion }}</div>
              </div>
            </div>
          </div>
        </el-card>

        <el-card v-if="detail.items?.length" style="margin-bottom: 16px">
          <template #header>
            <span>逐项核赔明细</span>
            <el-tag v-if="detail.status === 'pending_review'" type="warning" size="small" style="margin-left: 8px">
              可修改评分与备注
            </el-tag>
          </template>
          <el-table :data="detail.items" size="small">
            <el-table-column label="类型" width="80">
              <template #default="{ row }">
                <el-tag size="small" :type="itemTypeTag(row.item_type)">
                  {{ itemTypeLabel(row.item_type) }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="item_key" label="编号" width="120" />
            <el-table-column prop="item_desc" label="检查项" width="180" />
            <el-table-column prop="ai_opinion" label="AI 意见" />
            <el-table-column label="AI 分" width="80">
              <template #default="{ row }">
                <el-tag :type="row.ai_score >= 60 ? 'success' : 'danger'" size="small">
                  {{ row.ai_score }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="最终分" width="130">
              <template #default="{ row }">
                <el-input-number
                  v-if="detail?.status === 'pending_review'"
                  v-model="modifications[row.item_type + '|' + row.item_key].final_score"
                  :min="0"
                  :max="100"
                  size="small"
                  controls-position="right"
                  style="width: 100px"
                />
                <span v-else>{{ row.final_score ?? row.ai_score }}</span>
              </template>
            </el-table-column>
            <el-table-column label="核赔备注" width="200">
              <template #default="{ row }">
                <el-input
                  v-if="detail?.status === 'pending_review'"
                  v-model="modifications[row.item_type + '|' + row.item_key].comment"
                  size="small"
                  placeholder="可选"
                />
                <span v-else>{{ row.reviewer_comment || '—' }}</span>
              </template>
            </el-table-column>
          </el-table>
        </el-card>

        <el-card v-if="detail.status === 'pending_review'">
          <template #header>人工核赔确认</template>
          <el-form label-width="110px" style="max-width: 640px">
            <el-form-item label="核赔结论">
              <el-select v-model="decision" style="width: 100%">
                <el-option
                  v-for="opt in decisionOptions"
                  :key="opt.value"
                  :label="opt.label"
                  :value="opt.value"
                />
              </el-select>
            </el-form-item>
            <el-form-item label="核定赔付金额">
              <el-input-number
                v-model="approvedAmount"
                :min="0"
                :max="detail.claim_amount ?? undefined"
                :precision="2"
                :step="100"
                controls-position="right"
                style="width: 220px"
              />
              <span class="unit">元</span>
            </el-form-item>
            <el-form-item label="核赔意见">
              <el-input
                v-model="comment"
                type="textarea"
                :rows="3"
                placeholder="填写核赔意见（将展示给报案人）"
              />
            </el-form-item>
            <el-form-item>
              <el-button type="primary" :loading="confirming" @click="confirm">
                确认并发布核赔决定
              </el-button>
              <el-button @click="router.push('/adjudications')">暂不处理</el-button>
            </el-form-item>
          </el-form>
          <el-alert
            type="warning"
            :closable="false"
            title="AI 仅提供预审建议，核赔决定由核赔员确认并承担相应责任。服务重启后内存中的预审会话会失效，需重新发起预审。"
          />
        </el-card>
      </template>

      <el-card v-if="!auth.isStaff && detail.final_result">
        <template #header>理赔结论</template>
        <el-result
          :icon="detail.final_result.decision === 'reject' ? 'error' : 'success'"
          :title="DECISION_LABELS[detail.final_result.decision ?? ''] ?? '核赔结论'"
          :sub-title="detail.final_result.comment || ''"
        >
          <template #extra>
            <div class="final-amount">
              核定赔付金额：<b>{{ detail.final_result.approved_amount ?? 0 }}</b> 元
            </div>
          </template>
        </el-result>
      </el-card>

      <el-card v-else-if="!auth.isStaff && detail.status === 'processing'" style="text-align: center">
        <el-icon class="is-loading" style="font-size: 32px; color: #1677ff"><Loading /></el-icon>
        <p>核赔预审进行中，请稍候...</p>
      </el-card>
    </template>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Loading } from '@element-plus/icons-vue'
import {
  adjudicationsApi,
  type AdjudicationDetail,
  type ClaimDecision,
  type ConfirmModification,
} from '@/api/adjudications'
import { useAuthStore } from '@/stores/auth'
import { DECISION_LABELS, DECISION_TAG_TYPES, STATUS_LABELS, claimTypeLabel } from '@/constants/claims'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const detail = ref<AdjudicationDetail | null>(null)
const loading = ref(true)
const confirming = ref(false)
const decision = ref<ClaimDecision>('pay')
const approvedAmount = ref(0)
const comment = ref('')
const modifications = reactive<Record<string, { final_score: number; comment: string }>>({})

const decisionOptions = [
  { value: 'pay', label: '赔付' },
  { value: 'partial_pay', label: '部分赔付' },
  { value: 'supplement', label: '补件' },
  { value: 'investigate', label: '转调查' },
  { value: 'reject', label: '拒赔' },
]

let pollTimer: ReturnType<typeof setTimeout> | null = null
let mounted = false

const statusTitle = computed(() => {
  if (!detail.value) return ''
  if (detail.value.status === 'published') {
    return auth.isStaff ? '✅ 核赔决定已发布，案件已结案' : '✅ 核赔结论已发布'
  }
  if (detail.value.status === 'pending_review') return '⏳ AI 预审完成，等待核赔员确认'
  if (detail.value.status === 'failed') return '❌ 预审失败，请重新发起核赔'
  return '🔄 AI 正在执行三轨预审，请稍候...'
})

const statusAlertType = computed(() => {
  if (detail.value?.status === 'published') return 'success'
  if (detail.value?.status === 'pending_review') return 'warning'
  if (detail.value?.status === 'failed') return 'error'
  return 'info'
})

function statusType(status: string) {
  if (status === 'published') return 'success'
  if (status === 'pending_review') return 'warning'
  if (status === 'failed') return 'danger'
  return 'info'
}

function riskType(level: string) {
  if (level === 'high') return 'danger'
  if (level === 'medium') return 'warning'
  return 'info'
}

function riskLabel(level: string) {
  return ({ high: '高风险', medium: '中风险', low: '低风险' } as Record<string, string>)[level] ?? level
}

function itemTypeLabel(type: string) {
  return ({ rule: '规则', clause: '条款', amount: '金额' } as Record<string, string>)[type] ?? type
}

function itemTypeTag(type: string) {
  return ({ rule: 'info', clause: 'warning', amount: 'success' } as Record<string, 'info' | 'warning' | 'success'>)[type] ?? 'info'
}

function initForm(data: AdjudicationDetail) {
  decision.value = data.pre_review_summary?.ai_decision ?? 'investigate'
  approvedAmount.value = data.ai_amount ?? 0
  comment.value = ''
  for (const key of Object.keys(modifications)) delete modifications[key]
  for (const item of data.items ?? []) {
    modifications[`${item.item_type}|${item.item_key}`] = {
      final_score: item.final_score ?? item.ai_score,
      comment: item.reviewer_comment ?? '',
    }
  }
}

async function fetchDetail() {
  if (!mounted) return
  try {
    const { data } = await adjudicationsApi.get(route.params.adjudicationId as string)
    if (!mounted) return
    const previousStatus = detail.value?.status
    detail.value = data
    if (data.status !== 'processing') {
      stopPoll()
      if (data.status === 'pending_review' && previousStatus !== 'pending_review') {
        initForm(data)
      }
    }
  } catch {
    stopPoll()
  } finally {
    if (mounted) loading.value = false
  }
}

function collectModifications(): ConfirmModification[] {
  if (!detail.value?.items) return []
  return detail.value.items
    .filter(item => {
      const mod = modifications[`${item.item_type}|${item.item_key}`]
      return mod && (mod.final_score !== item.ai_score || (mod.comment && mod.comment !== item.reviewer_comment))
    })
    .map(item => {
      const mod = modifications[`${item.item_type}|${item.item_key}`]
      return {
        item_type: item.item_type,
        item_key: item.item_key,
        final_score: mod.final_score,
        comment: mod.comment || undefined,
      }
    })
}

async function confirm() {
  if (!detail.value) return
  const mods = collectModifications()
  const pre = detail.value.pre_review_summary
  const changed = mods.length > 0
    || decision.value !== pre?.ai_decision
    || approvedAmount.value !== (detail.value.ai_amount ?? 0)
  confirming.value = true
  try {
    await adjudicationsApi.confirm(detail.value.adjudication_id, {
      action: changed ? 'modify' : 'approve',
      decision: decision.value,
      approved_amount: approvedAmount.value,
      modifications: mods,
      comment: comment.value,
    })
    ElMessage.success('核赔决定已发布')
    await fetchDetail()
  } catch { /* interceptor */ } finally {
    confirming.value = false
  }
}

function stopPoll() {
  if (pollTimer) { clearTimeout(pollTimer); pollTimer = null }
}

onMounted(() => {
  mounted = true
  fetchDetail()
  const schedulePoll = () => {
    pollTimer = setTimeout(async () => {
      await fetchDetail()
      if (mounted && detail.value?.status === 'processing') {
        schedulePoll()
      }
    }, 5_000)
  }
  schedulePoll()
})

onUnmounted(() => {
  mounted = false
  stopPoll()
})
</script>

<style scoped>
.adjudication-detail { max-width: 1100px; }
.loading-state { margin-top: 24px; }
.score-card { text-align: center; padding: 6px 0; }
.score-num { font-size: 34px; font-weight: 700; color: #1677ff; line-height: 1.1; }
.score-num.small { font-size: 26px; }
.score-label { font-size: 13px; color: #8c8c8c; margin-top: 4px; }
.pre-decision-row { display: flex; align-items: center; gap: 16px; margin-bottom: 10px; flex-wrap: wrap; }
.pre-amount { font-size: 14px; color: #595959; }
.pre-amount b { color: #1d4ed8; font-size: 16px; }
.rationale-list { margin: 8px 0 0; padding-left: 20px; font-size: 14px; line-height: 1.8; color: #595959; }
.review-comment { margin-top: 10px; font-size: 14px; color: #595959; background: #fafafa; padding: 8px 12px; border-radius: 4px; }
.risk-list { display: flex; flex-direction: column; gap: 10px; }
.risk-item { display: flex; align-items: flex-start; gap: 10px; }
.risk-body { flex: 1; }
.risk-title { font-weight: 500; font-size: 14px; }
.risk-desc { font-size: 13px; color: #595959; line-height: 1.6; }
.risk-suggestion { font-size: 12.5px; color: #d46b08; margin-top: 2px; }
.unit { margin-left: 8px; font-size: 13px; color: #8c8c8c; }
.final-amount { font-size: 16px; color: #1d4ed8; }
.final-amount b { font-size: 26px; }
</style>
