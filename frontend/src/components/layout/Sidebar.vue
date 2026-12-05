<template>
  <div class="sidebar">
    <div class="logo">
      <span>🛡️ ClaimGuide</span>
    </div>
    <nav class="nav-list">
      <RouterLink to="/dashboard" class="nav-item" :class="{ 'nav-item--active': isActive('/dashboard') }">
        <el-icon><House /></el-icon>
        <span>首页</span>
      </RouterLink>

      <RouterLink to="/qa" class="nav-item" :class="{ 'nav-item--active': isActive('/qa') }">
        <el-icon><ChatDotRound /></el-icon>
        <span>条款问答</span>
      </RouterLink>

      <RouterLink to="/claims" class="nav-item" :class="{ 'nav-item--active': isActive('/claims') }">
        <el-icon><Document /></el-icon>
        <span>案件审核</span>
      </RouterLink>

      <RouterLink to="/adjudications" class="nav-item" :class="{ 'nav-item--active': isActive('/adjudications') }">
        <el-icon><Stamp /></el-icon>
        <span>{{ auth.isStaff ? '核赔工作台' : '理赔结论' }}</span>
      </RouterLink>

      <RouterLink to="/guidance" class="nav-item" :class="{ 'nav-item--active': isActive('/guidance') }">
        <el-icon><Compass /></el-icon>
        <span>理赔引导</span>
      </RouterLink>

      <!-- 核赔运营菜单（仅 adjuster/supervisor/admin 可见） -->
      <template v-if="auth.isStaff">
        <div class="nav-divider" />
        <RouterLink to="/knowledge/pending" class="nav-item" :class="{ 'nav-item--active': isActive('/knowledge/pending') }">
          <el-icon><Collection /></el-icon>
          <span>条款知识库运营</span>
        </RouterLink>
      </template>
    </nav>
  </div>
</template>

<script setup lang="ts">
import { useRoute } from 'vue-router'
import {
  House, ChatDotRound, Document, Stamp, Compass, Collection,
} from '@element-plus/icons-vue'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const route = useRoute()

// 仅用于子路由高亮（纯视觉反馈，不参与导航逻辑）
function isActive(prefix: string) {
  return route.path === prefix || route.path.startsWith(prefix + '/')
}
</script>

<style scoped>
.sidebar {
  height: 100%;
  display: flex;
  flex-direction: column;
}

.logo {
  height: 56px;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #fff;
  font-size: 16px;
  font-weight: 600;
  border-bottom: 1px solid #ffffff1a;
  flex-shrink: 0;
}

.nav-list {
  display: flex;
  flex-direction: column;
  padding: 4px 0;
  flex: 1;
}

.nav-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 13px 20px;
  color: #ffffffa6;
  text-decoration: none;
  font-size: 14px;
  cursor: pointer;
  transition: background-color 0.2s, color 0.2s;
  user-select: none;
}

.nav-item:hover {
  background-color: #ffffff14;
  color: #fff;
}

.nav-item--active {
  background-color: #1677ff;
  color: #fff;
}

.nav-item .el-icon {
  font-size: 16px;
  flex-shrink: 0;
}

.nav-divider {
  border: none;
  border-top: 1px solid #ffffff1a;
  margin: 8px 0;
}
</style>
