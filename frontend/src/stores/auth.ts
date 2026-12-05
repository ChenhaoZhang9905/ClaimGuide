import { defineStore } from 'pinia'
import { ref, computed } from 'vue'

export type UserRole = 'claimant' | 'adjuster' | 'supervisor' | 'admin'

interface UserInfo {
  userId: string
  role: UserRole
  tenantId: string
  username?: string
}

const TOKEN_KEY = 'claimguide-token'
const USER_KEY = 'claimguide-user'

export const useAuthStore = defineStore('auth', () => {
  const token = ref<string | null>(localStorage.getItem(TOKEN_KEY))
  const user = ref<UserInfo | null>((() => {
    try {
      return JSON.parse(localStorage.getItem(USER_KEY) ?? 'null')
    } catch {
      return null
    }
  })())

  const isLoggedIn = computed(() => !!token.value)
  const isStaff = computed(() =>
    user.value?.role === 'adjuster'
    || user.value?.role === 'supervisor'
    || user.value?.role === 'admin'
  )

  function login(accessToken: string, userInfo: UserInfo) {
    token.value = accessToken
    user.value = userInfo
    localStorage.setItem(TOKEN_KEY, accessToken)
    localStorage.setItem(USER_KEY, JSON.stringify(userInfo))
  }

  function logout() {
    token.value = null
    user.value = null
    localStorage.removeItem(TOKEN_KEY)
    localStorage.removeItem(USER_KEY)
  }

  return { token, user, isLoggedIn, isStaff, login, logout }
})
