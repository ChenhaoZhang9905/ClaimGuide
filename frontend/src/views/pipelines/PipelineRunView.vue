<template>
  <div class="pipeline-run">
    <el-card v-loading="!detail">
      <template #header>
        <div class="header">
          <span>理赔全流程 · {{ detail?.pipeline_id?.slice(0, 8) ?? '加载中' }}</span>
          <div class="header-right">
            <el-tag v-if="detail" :type="statusType" size="small">{{ statusLabel }}</el-tag>
            <el-button :icon="Refresh" circle size="small" @click="load" />
          </div>
        </div>
      </template>

      <el-steps :active="activeStep" finish-status="success" align-center style="margin-bottom: 24px">
        <el-step title="案件初审" description="六维评分 + 问题诊断" />
        <el-step title="核赔预审" description="三轨并行 + 风险标记" />
        <el-step title="人工确认" description="核赔员签字后发布" />
      </el-steps>

      <el-alert
        v-if="detail?.status === 'failed'"
        type="error"
        :closable="false"
        :title="detail.error_msg || 'Pipeline 执行失败'"
        style="margin-bottom: 16px"
      />
      <el-alert
        v-else-if="detail?.status === 'awaiting_review'"
        type="warning"
        :closable="false"
        title="AI 预审已完成，等待核赔员确认。模型只出建议，赔付决定由人签字。"
        style="margin-bottom: 16px"
      />
      <el-alert
        v-else-if="detail?.status === 'published'"
        type="success"
        :closable="false"
        title="核赔决定已发布，案件已结案。"
        style="margin-bottom: 16px"
      />

      <el-descriptions v-if="detail" :column="2" border>
        <el-descriptions-item label="案件号">{{ detail.case_no ?? '—' }}</el-descriptions-item>
        <el-descriptions-item label="当前步骤">{{ stepLabel }}</el-descriptions-item>
        <el-descriptions-item label="初审状态">
          {{ detail.review?.status ?? '—' }}
          <span v-if="detail.review?.weighted_score != null" class="score">
            · {{ Number(detail.review.weighted_score).toFixed(1) }} 分
          </span>
        </el-descriptions-item>
        <el-descriptions-item label="初审建议">
          {{ recommendationLabel(detail.review?.recommendation) }}
          <el-tag v-if="detail.review?.risk_level" size="small" style="margin-left: 8px">
            风险 {{ riskLabel(detail.review.risk_level) }}
          </el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="核赔状态">
          {{ adjudicationLabel(detail.adjudication?.status) }}
        </el-descriptions-item>
        <el-descriptions-item label="AI 建议金额">
          <span v-if="detail.adjudication?.ai_amount != null">
            ¥{{ Number(detail.adjudication.ai_amount).toFixed(2) }}
          </span>
          <span v-else>—</span>
        </el-descriptions-item>
        <el-descriptions-item label="核定金额">
          <span v-if="detail.adjudication?.approved_amount != null">
            ¥{{ Number(detail.adjudication.approved_amount).toFixed(2) }}
          </span>
          <span v-else>—</span>
        </el-descriptions-item>
        <el-descriptions-item label="核赔结论">
          {{ decisionLabel(detail.adjudication?.decision) }}
        </el-descriptions-item>
      </el-descriptions>

      <div class="actions" v-if="detail">
        <el-button v-if="detail.review_id" @click="router.push(`/claims/${detail.review_id}`)">
          查看初审报告
        </el-button>
        <el-button
          v-if="detail.adjudication_id && detail.status !== 'published'"
          type="primary"
          @click="router.push(`/adjudications/${detail.adjudication_id}`)"
        >
          去核赔工作台
        </el-button>
        <el-button v-if="detail.status === 'published'" type="success" @click="router.push('/claims')">
          返回案件列表
        </el-button>
      </div>
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Refresh } from '@element-plus/icons-vue'
import { pipelinesApi, type PipelineDetail } from '@/api/pipelines'

const route = useRoute()
const router = useRouter()
const pipelineId = route.params.pipelineId as string
const detail = ref<PipelineDetail | null>(null)
let timer: number | undefined

const activeStep = computed(() => {
  const step = detail.value?.current_step
  if (step === 'done') return 3
  if (step === 'adjudication') return 1
  return 0
})

const statusLabel = computed(() => {
  const s = detail.value?.status
  return s === 'running' ? '执行中'
    : s === 'awaiting_review' ? '待人工确认'
    : s === 'published' ? '已发布'
    : s === 'failed' ? '失败' : '—'
})

const statusType = computed(() => {
  const s = detail.value?.status
  return s === 'running' ? 'info'
    : s === 'awaiting_review' ? 'warning'
    : s === 'published' ? 'success'
    : s === 'failed' ? 'danger' : 'info'
})

const stepLabel = computed(() => {
  const s = detail.value?.current_step
  return s === 'review' ? '案件初审' : s === 'adjudication' ? '核赔预审' : '完成'
})

function recommendationLabel(v?: string | null) {
  return ({ pay: '建议赔付', partial_pay: '部分赔付', reject: '建议拒赔', supplement: '补件', investigate: '转调查' } as Record<string, string>)[v ?? ''] ?? '—'
}
function decisionLabel(v?: string | null) {
  return ({ pay: '赔付', partial_pay: '部分赔付', reject: '拒赔', supplement: '补件', investigate: '转调查' } as Record<string, string>)[v ?? ''] ?? '—'
}
function adjudicationLabel(v?: string | null) {
  return ({ processing: '预审中', pending_review: '待人工确认', published: '已发布', failed: '失败' } as Record<string, string>)[v ?? ''] ?? '—'
}
function riskLabel(v: string) {
  return ({ high: '高', medium: '中', low: '低' } as Record<string, string>)[v] ?? v
}

async function load() {
  try {
    detail.value = await pipelinesApi.get(pipelineId)
    if (detail.value.status === 'published' || detail.value.status === 'failed') stop()
  } catch { /* 错误由拦截器提示 */ }
}

function stop() {
  if (timer) {
    window.clearInterval(timer)
    timer = undefined
  }
}

onMounted(() => {
  load()
  timer = window.setInterval(load, 3000)
})
onUnmounted(stop)
</script>

<style scoped>
.pipeline-run { max-width: 960px; }
.header { display: flex; align-items: center; justify-content: space-between; }
.header-right { display: flex; align-items: center; gap: 8px; }
.score { color: #6b7280; font-size: 12px; }
.actions { margin-top: 20px; display: flex; gap: 8px; }
</style>
