<template>
  <div class="claim-report">
    <el-page-header @back="router.push('/claims')" title="返回" content="案件初审报告" />

    <div v-if="loading" style="margin-top: 24px">
      <el-skeleton :rows="10" animated />
    </div>

    <template v-else-if="review?.status === 'done' && review.dimension_scores">
      <el-card style="margin: 16px 0; text-align: center">
        <div class="total-score">{{ review.weighted_score?.toFixed(1) }}</div>
        <div class="total-label">初审综合评分（满分 100）</div>
        <div class="total-comment" v-if="review.summary?.overall_comment">
          {{ review.summary.overall_comment }}
        </div>
        <div class="total-actions">
          <el-tag v-if="review.summary?.recommendation" :type="recommendationType(review.summary.recommendation)" size="large">
            {{ RECOMMENDATION_LABELS[review.summary.recommendation] ?? review.summary.recommendation }}
          </el-tag>
          <el-tag v-if="review.summary?.risk_level" size="large" type="info">
            风险等级：{{ riskLabel(review.summary.risk_level) }}
          </el-tag>
          <el-tag v-if="review.claim_type" size="large" type="info">
            {{ claimTypeLabel(review.claim_type) }}
          </el-tag>
        </div>
      </el-card>

      <el-card v-if="review.structured" style="margin-bottom: 16px">
        <template #header>案件结构化信息</template>
        <el-descriptions :column="3" border size="small">
          <el-descriptions-item label="案件号">{{ review.structured.case_no || review.case_no || '—' }}</el-descriptions-item>
          <el-descriptions-item label="报案人">{{ review.structured.claimant_name || '—' }}</el-descriptions-item>
          <el-descriptions-item label="保单号">{{ review.structured.policy?.policy_no || '—' }}</el-descriptions-item>
          <el-descriptions-item label="产品名称">{{ review.structured.policy?.product_name || '—' }}</el-descriptions-item>
          <el-descriptions-item label="出险日期">{{ review.structured.incident_date || '—' }}</el-descriptions-item>
          <el-descriptions-item label="报案日期">{{ review.structured.report_date || '—' }}</el-descriptions-item>
          <el-descriptions-item label="出险地点" :span="2">{{ review.structured.incident_location || '—' }}</el-descriptions-item>
          <el-descriptions-item label="索赔金额">{{ review.structured.claimed_amount ?? '—' }} 元</el-descriptions-item>
          <el-descriptions-item label="出险经过" :span="3">{{ review.structured.incident_description || '—' }}</el-descriptions-item>
          <el-descriptions-item label="人伤情况" :span="2">{{ review.structured.injury_description || '—' }}</el-descriptions-item>
          <el-descriptions-item label="缺失单证">
            <span v-if="!review.structured.missing_documents?.length">无</span>
            <el-tag
              v-for="doc in review.structured.missing_documents"
              :key="doc"
              type="warning"
              size="small"
              style="margin-right: 4px"
            >{{ doc }}</el-tag>
          </el-descriptions-item>
        </el-descriptions>

        <div v-if="review.structured.loss_items?.length" class="loss-section">
          <div class="section-title">损失项目</div>
          <el-table :data="review.structured.loss_items" size="small">
            <el-table-column prop="item" label="损失项目" />
            <el-table-column label="索赔金额（元）" width="140">
              <template #default="{ row }">{{ row.claimed_amount }}</template>
            </el-table-column>
            <el-table-column prop="evidence" label="材料依据" />
          </el-table>
        </div>
      </el-card>

      <el-row :gutter="16" style="margin-bottom: 16px">
        <el-col
          :span="8"
          v-for="dim in review.dimension_scores"
          :key="dim.dimension"
          style="margin-bottom: 16px"
        >
          <DimensionScoreCard
            :dimension="dim.dimension"
            :score="dim.score"
            :weight="dim.weight"
            :issues="dim.issues"
            :suggestions="dim.suggestions"
          />
        </el-col>
      </el-row>

      <el-card v-if="review.issues?.length" style="margin-bottom: 16px">
        <template #header>问题清单（按优先级排序）</template>
        <el-table :data="review.issues" size="small">
          <el-table-column label="优先级" width="80">
            <template #default="{ row }">
              <el-tag :type="priorityType(row.priority)" size="small">{{ priorityLabel(row.priority) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="dimension" label="维度" width="110" />
          <el-table-column prop="description" label="问题描述" />
          <el-table-column prop="location" label="材料位置" width="180" />
          <el-table-column prop="suggestion" label="处理建议" />
        </el-table>
      </el-card>

      <el-card v-if="review.summary">
        <template #header>综合初审意见</template>
        <el-row :gutter="16">
          <el-col :span="12">
            <div class="summary-section">
              <div class="summary-title">🔍 核心发现</div>
              <ul>
                <li v-for="(h, i) in review.summary.key_findings" :key="i">{{ h }}</li>
              </ul>
            </div>
          </el-col>
          <el-col :span="12">
            <div class="summary-section">
              <div class="summary-title">✅ 后续动作</div>
              <ul>
                <li v-for="(c, i) in review.summary.next_actions" :key="i">{{ c }}</li>
              </ul>
            </div>
          </el-col>
        </el-row>
        <div class="amount-line">
          <b>建议赔付金额：</b>{{ review.summary.suggested_amount?.toFixed(2) }} 元
        </div>
      </el-card>

      <!-- 核赔入口（核赔员/主管/管理员） -->
      <el-card v-if="auth.isStaff" style="margin-top: 16px">
        <div class="adjudication-bar">
          <div>
            <div class="adjudication-title">核赔决策</div>
            <div class="adjudication-desc">基于本初审报告发起三轨核赔预审，预审完成后进入人工确认。</div>
          </div>
          <div>
            <el-button
              v-if="existingAdjudication"
              type="primary"
              @click="router.push(`/adjudications/${existingAdjudication.adjudication_id}`)"
            >
              查看核赔单（{{ STATUS_LABELS[existingAdjudication.status] ?? existingAdjudication.status }}）
            </el-button>
            <el-button
              v-else
              type="primary"
              :loading="starting"
              @click="startAdjudication"
            >
              发起核赔预审
            </el-button>
          </div>
        </div>
      </el-card>
    </template>

    <el-card v-else-if="review?.status === 'processing'" style="margin-top: 16px; text-align: center">
      <el-icon class="is-loading" style="font-size: 32px; color: #1677ff"><Loading /></el-icon>
      <p>AI 正在初审案件材料，请稍候...</p>
      <p style="color: #8c8c8c; font-size: 13px">通常需要 30-60 秒</p>
      <p v-if="transientError" style="color: #d46b08; font-size: 13px">{{ transientError }}</p>
    </el-card>

    <el-card v-else-if="review?.status === 'failed'" style="margin-top: 16px; text-align: center">
      <el-result icon="error" title="初审失败" :sub-title="review?.error_msg || '请重新上传案件材料'">
        <template #extra>
          <el-button type="primary" @click="router.push('/claims')">重新上传</el-button>
        </template>
      </el-result>
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Loading } from '@element-plus/icons-vue'
import { claimsApi, type ReviewDetail } from '@/api/claims'
import { adjudicationsApi, type AdjudicationListItem } from '@/api/adjudications'
import DimensionScoreCard from '@/components/claims/DimensionScoreCard.vue'
import { useAuthStore } from '@/stores/auth'
import {
  RECOMMENDATION_LABELS,
  STATUS_LABELS,
  claimTypeLabel,
} from '@/constants/claims'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const loading = ref(true)
const review = ref<ReviewDetail | null>(null)
const transientError = ref('')
const existingAdjudication = ref<AdjudicationListItem | null>(null)
const starting = ref(false)
let pollTimer: ReturnType<typeof setTimeout> | null = null
let mounted = false

function priorityType(p: string) {
  if (p === 'high') return 'danger'
  if (p === 'medium') return 'warning'
  return 'info'
}

function priorityLabel(p: string) {
  return ({ high: '高', medium: '中', low: '低' } as Record<string, string>)[p] ?? p
}

function riskLabel(level: string) {
  return ({ high: '高', medium: '中', low: '低' } as Record<string, string>)[level] ?? level
}

function recommendationType(rec: string) {
  const map: Record<string, 'success' | 'warning' | 'danger' | 'info' | 'primary'> = {
    pay: 'success',
    partial_pay: 'warning',
    reject: 'danger',
    supplement: 'info',
    investigate: 'primary',
  }
  return map[rec] ?? 'info'
}

async function fetchReview() {
  if (!mounted) return
  try {
    const { data } = await claimsApi.getReview(route.params.reviewId as string)
    if (!mounted) return
    transientError.value = ''
    review.value = data
    if (data.status !== 'processing') {
      stopPoll()
      if (data.status === 'done' && auth.isStaff) fetchExistingAdjudication()
    }
  } catch {
    if (mounted) transientError.value = '服务短暂不可用，正在自动重试...'
  } finally {
    if (mounted) loading.value = false
  }
}

async function fetchExistingAdjudication() {
  try {
    const { data } = await adjudicationsApi.getByReview(route.params.reviewId as string)
    existingAdjudication.value = {
      adjudication_id: data.adjudication_id,
      case_id: data.case_id,
      review_id: data.review_id,
      case_no: data.case_no,
      claim_type: data.claim_type,
      status: data.status,
      decision: data.decision,
      ai_amount: data.ai_amount,
      approved_amount: data.approved_amount,
      created_at: data.created_at,
    }
  } catch {
    // 404：尚未发起核赔
    existingAdjudication.value = null
  }
}

async function startAdjudication() {
  if (!review.value) return
  starting.value = true
  try {
    const { data } = await adjudicationsApi.start(review.value.review_id)
    ElMessage.success(data.message || '核赔预审已启动')
    router.push(`/adjudications/${data.adjudication_id}`)
  } catch { /* interceptor */ } finally {
    starting.value = false
  }
}

function stopPoll() {
  if (pollTimer) { clearTimeout(pollTimer); pollTimer = null }
}

onMounted(() => {
  mounted = true
  fetchReview()
  const schedulePoll = () => {
    if (!mounted) return
    pollTimer = setTimeout(async () => {
      await fetchReview()
      if (mounted && (!review.value || review.value.status === 'processing')) {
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
.claim-report { max-width: 1100px; }
.total-score { font-size: 56px; font-weight: 700; color: #1677ff; line-height: 1; }
.total-label { font-size: 14px; color: #8c8c8c; margin: 4px 0 8px; }
.total-comment { font-size: 14px; color: #595959; max-width: 700px; margin: 0 auto; }
.total-actions { display: flex; justify-content: center; gap: 8px; margin-top: 12px; flex-wrap: wrap; }
.summary-section { margin-bottom: 12px; }
.summary-title { font-weight: 500; margin-bottom: 6px; }
.summary-section ul { padding-left: 20px; margin: 0; font-size: 14px; line-height: 1.8; }
.amount-line { margin-top: 12px; font-size: 15px; color: #1d4ed8; }
.loss-section { margin-top: 16px; }
.section-title { font-weight: 500; margin-bottom: 8px; }
.adjudication-bar { display: flex; align-items: center; justify-content: space-between; gap: 16px; }
.adjudication-title { font-weight: 600; margin-bottom: 4px; }
.adjudication-desc { font-size: 13px; color: #8c8c8c; }
</style>
