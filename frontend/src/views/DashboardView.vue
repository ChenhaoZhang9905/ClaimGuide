<template>
  <div class="dashboard">
    <div class="welcome">
      <h2>欢迎回来，{{ auth.user?.username ?? auth.user?.userId }}</h2>
      <p>条款查询、案件初审、核赔决策与理赔引导，一个入口完成</p>
    </div>

    <el-row :gutter="16" style="margin-bottom: 16px">
      <el-col :span="24">
        <el-card
          class="ai-assistant-card"
          shadow="hover"
          @click="router.push('/chat')"
        >
          <div class="ai-card-content">
            <div class="ai-card-left">
              <span class="ai-icon">✨</span>
              <div>
                <div class="ai-title">理赔 AI 助手</div>
                <div class="ai-desc">直接描述您的需求，AI 自动识别意图并路由到最合适的 Agent — 支持初审与核赔多 Agent 协同</div>
              </div>
            </div>
            <el-button type="primary" size="default">立即体验 →</el-button>
          </div>
        </el-card>
      </el-col>
    </el-row>

    <el-row :gutter="16" class="feature-cards">
      <el-col :span="6" v-for="card in featureCards" :key="card.route">
        <el-card
          class="feature-card"
          shadow="hover"
          @click="router.push(card.route)"
        >
          <div class="card-icon">{{ card.icon }}</div>
          <div class="card-title">{{ card.title }}</div>
          <div class="card-desc">{{ card.desc }}</div>
          <el-button type="primary" plain size="small" style="margin-top: 12px">
            {{ card.action }}
          </el-button>
        </el-card>
      </el-col>
    </el-row>

    <el-card class="role-card" shadow="never">
      <div class="role-row">
        <span class="role-label">当前角色</span>
        <el-tag :type="roleTagType" size="small">{{ roleLabel }}</el-tag>
        <span class="role-desc">{{ roleDesc }}</span>
      </div>
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'

const router = useRouter()
const auth = useAuthStore()

const featureCards = [
  {
    icon: '📚',
    title: '条款知识问答',
    desc: '基于保单条款与理赔知识库的 RAG 问答，答案可溯源',
    action: '开始问答',
    route: '/qa',
  },
  {
    icon: '📋',
    title: '案件智能审核',
    desc: '上传案件材料，六维度初审 + 问题清单 + 处理建议',
    action: '提交案件',
    route: '/claims',
  },
  {
    icon: '⚖️',
    title: '核赔决策',
    desc: '规则轨 / 条款匹配轨 / 金额核算轨三轨预审，人工确认后发布',
    action: '进入工作台',
    route: '/adjudications',
  },
  {
    icon: '🧭',
    title: '理赔引导',
    desc: '分阶段采集案情、核对单证、说明流程，生成材料准备度报告',
    action: '开始引导',
    route: '/guidance',
  },
]

const roleLabel = computed(() => {
  const map: Record<string, string> = {
    claimant: '报案人',
    adjuster: '核赔员',
    supervisor: '理赔主管',
    admin: '管理员',
  }
  return map[auth.user?.role ?? ''] ?? '未知'
})

const roleTagType = computed(() => {
  const map: Record<string, string> = {
    claimant: 'info',
    adjuster: 'success',
    supervisor: 'warning',
    admin: 'danger',
  }
  return (map[auth.user?.role ?? ''] ?? 'info') as 'info' | 'success' | 'warning' | 'danger'
})

const roleDesc = computed(() => {
  if (auth.isStaff) return '可审阅全部案件、发起核赔预审并确认核赔决定'
  return '可管理自己的理赔案件、查看已发布的核赔结论并接受理赔引导'
})
</script>

<style scoped>
.dashboard {
  max-width: 1100px;
}
.welcome {
  margin-bottom: 24px;
}
.welcome h2 {
  margin: 0 0 4px;
  font-size: 22px;
}
.welcome p {
  margin: 0;
  color: #8c8c8c;
}
.ai-assistant-card {
  cursor: pointer;
  background: linear-gradient(135deg, #f0f7ff 0%, #e6f4ff 100%);
  border: 1px solid #bae0ff;
  transition: transform 0.2s;
}
.ai-assistant-card:hover { transform: translateY(-2px); }
.ai-card-content {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px 0;
}
.ai-card-left {
  display: flex;
  align-items: center;
  gap: 16px;
}
.ai-icon { font-size: 36px; }
.ai-title {
  font-size: 17px;
  font-weight: 600;
  color: #1677ff;
  margin-bottom: 4px;
}
.ai-desc {
  font-size: 13px;
  color: #595959;
}
.feature-card {
  cursor: pointer;
  text-align: center;
  padding: 8px 0;
  transition: transform 0.2s;
}
.feature-card:hover {
  transform: translateY(-2px);
}
.card-icon {
  font-size: 40px;
  margin-bottom: 12px;
}
.card-title {
  font-size: 16px;
  font-weight: 600;
  margin-bottom: 8px;
}
.card-desc {
  font-size: 13px;
  color: #8c8c8c;
  line-height: 1.5;
  min-height: 48px;
}
.role-card {
  margin-top: 16px;
}
.role-row {
  display: flex;
  align-items: center;
  gap: 10px;
}
.role-label {
  font-size: 13px;
  color: #8c8c8c;
}
.role-desc {
  font-size: 13px;
  color: #595959;
}
</style>
