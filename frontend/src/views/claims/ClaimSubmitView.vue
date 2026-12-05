<template>
  <div class="claim-submit">
    <el-card>
      <template #header><span>📋 提交理赔案件材料</span></template>

      <el-form :model="form" label-width="100px" style="max-width: 640px">
        <el-form-item label="险种">
          <el-select v-model="form.claimType" style="width: 100%">
            <el-option
              v-for="opt in CLAIM_TYPE_OPTIONS"
              :key="opt.value"
              :label="opt.label"
              :value="opt.value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="关联保单（可选）">
          <el-select
            v-model="form.policyNo"
            placeholder="选择保单/产品（可选）"
            clearable
            style="width: 100%"
          >
            <el-option
              v-for="p in policies"
              :key="p.policy_id"
              :label="`${p.policy_no} · ${p.product_name}`"
              :value="p.policy_no"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="索赔金额">
          <el-input-number
            v-model="form.claimAmount"
            :min="0"
            :precision="2"
            :step="100"
            controls-position="right"
            style="width: 220px"
          />
          <span class="unit">元</span>
        </el-form-item>
        <el-form-item label="案情简述">
          <el-input
            v-model="form.description"
            type="textarea"
            :rows="3"
            placeholder="简要说明出险时间、地点、经过与损失情况（可选）"
          />
        </el-form-item>
        <el-form-item label="案件材料">
          <div class="file-picker">
            <el-button type="default" :icon="UploadFilled" @click="triggerFilePicker">
              选择 PDF 材料
            </el-button>
            <input
              ref="fileInputRef"
              type="file"
              accept=".pdf"
              style="display: none"
              @change="handleFileChange"
            />
            <span v-if="selectedFile" class="file-name">{{ selectedFile.name }}</span>
            <el-button v-if="selectedFile" text type="danger" size="small" @click="clearFile">
              移除
            </el-button>
          </div>
          <div class="upload-tip">支持 PDF（报案记录、事故证明、定损单、医疗票据、发票等合并为一个文件），最大 20MB</div>
        </el-form-item>
        <el-form-item>
          <el-checkbox v-model="autoPipeline">
            初审完成后自动进入核赔预审（Pipeline）
          </el-checkbox>
        </el-form-item>
        <el-form-item>
          <el-button
            type="primary"
            :loading="loading"
            :disabled="!selectedFile"
            @click="handleUpload"
          >
            {{ autoPipeline ? '上传并启动全流程' : '上传并开始初审' }}
          </el-button>
        </el-form-item>
      </el-form>
    </el-card>

    <el-card style="margin-top: 16px">
      <template #header>
        <span>历史案件初审</span>
        <el-button style="float: right" :icon="Refresh" circle size="small" @click="fetchHistory" />
      </template>
      <el-empty v-if="!history.length" description="暂无案件记录" />
      <el-table v-else :data="history" size="small">
        <el-table-column prop="case_no" label="案件号" width="200" />
        <el-table-column label="险种" width="90">
          <template #default="{ row }">{{ claimTypeLabel(row.claim_type) }}</template>
        </el-table-column>
        <el-table-column prop="created_at" label="提交时间" width="180" />
        <el-table-column label="初审评分" width="100">
          <template #default="{ row }">
            <span v-if="row.weighted_score !== null && row.weighted_score !== undefined">
              {{ Number(row.weighted_score).toFixed(1) }}
            </span>
            <el-tag v-else type="info" size="small">{{ row.status === 'failed' ? '失败' : '处理中' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="170">
          <template #default="{ row }">
            <el-button text type="primary" size="small" @click="router.push(`/claims/${row.review_id}`)">
              查看报告
            </el-button>
            <el-button text type="danger" size="small" @click="handleDelete(row.review_id)">
              删除
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { UploadFilled, Refresh } from '@element-plus/icons-vue'
import {
  claimsApi,
  type ReviewListItem,
  type PolicyItem,
} from '@/api/claims'
import { pipelinesApi } from '@/api/pipelines'
import { CLAIM_TYPE_OPTIONS, claimTypeLabel } from '@/constants/claims'

const router = useRouter()
const loading = ref(false)
const selectedFile = ref<File | null>(null)
const fileInputRef = ref<HTMLInputElement | null>(null)
const autoPipeline = ref(false)
const history = ref<ReviewListItem[]>([])
const policies = ref<PolicyItem[]>([])

const form = reactive({
  claimType: 'auto',
  policyNo: '',
  claimAmount: undefined as number | undefined,
  description: '',
})

function triggerFilePicker() {
  fileInputRef.value?.click()
}

function handleFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0] ?? null
  if (file && file.size > 20 * 1024 * 1024) {
    ElMessage.error('文件超过 20MB 限制')
    input.value = ''
    return
  }
  selectedFile.value = file
}

function clearFile() {
  selectedFile.value = null
  if (fileInputRef.value) fileInputRef.value.value = ''
}

async function handleUpload() {
  if (!selectedFile.value) return
  loading.value = true
  try {
    if (autoPipeline.value) {
      const data = await pipelinesApi.start(selectedFile.value, {
        claim_type: form.claimType,
        policy_no: form.policyNo || undefined,
        claim_amount: form.claimAmount,
      })
      ElMessage.success(data.message || 'Pipeline 已启动')
      router.push(`/pipelines/${data.pipeline_id}`)
      return
    }
    const { data } = await claimsApi.upload(selectedFile.value, {
      claim_type: form.claimType,
      policy_no: form.policyNo || undefined,
      claim_amount: form.claimAmount,
    })
    ElMessage.success(data.message || '上传成功，AI 正在初审...')
    router.push(`/claims/${data.review_id}`)
  } finally {
    loading.value = false
  }
}

async function handleDelete(reviewId: string) {
  try {
    await claimsApi.deleteReview(reviewId)
    history.value = history.value.filter(r => r.review_id !== reviewId)
    ElMessage.success('已删除')
  } catch { /* error handled by client interceptor */ }
}

async function fetchHistory() {
  try {
    const { data } = await claimsApi.listReviews()
    history.value = data.items
  } catch { /* ignore */ }
}

async function fetchPolicies() {
  try {
    const { data } = await claimsApi.listPolicies()
    policies.value = data.items
  } catch { /* ignore */ }
}

onMounted(() => {
  fetchHistory()
  fetchPolicies()
})
</script>

<style scoped>
.claim-submit { max-width: 900px; }
.file-picker { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.file-name { font-size: 13px; color: #595959; max-width: 300px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.upload-tip { font-size: 12px; color: #8c8c8c; margin-top: 8px; }
.unit { margin-left: 8px; font-size: 13px; color: #8c8c8c; }
</style>
