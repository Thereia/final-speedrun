<script setup lang="ts">
import { ref } from 'vue'
import ChatBox from '../components/ChatBox/index.vue'
import DocumentPanel from '../components/DocumentPanel/index.vue'
import LearningPathToggle from '../components/LearningPathToggle/index.vue'
import { useAuthStore } from '../stores/auth'

const auth = useAuthStore()

/** 移动端（< 768px）文档面板抽屉开关；桌面端该状态不生效 */
const isPanelOpen = ref(false)

function togglePanel(): void {
  isPanelOpen.value = !isPanelOpen.value
}

function closePanel(): void {
  isPanelOpen.value = false
}

/** 退出登录：清掉本地 token 与会话缓存，App.vue 依据 isLoggedIn 切回登录页 */
function logout(): void {
  auth.logout()
  isPanelOpen.value = false
}
</script>

<template>
  <div class="home">
    <header class="home__header">
      <div class="home__brand">
        <h1 class="home__title">Final Speedrun</h1>
        <p class="home__subtitle">多路径智能学习助手</p>
      </div>

      <LearningPathToggle class="home__paths" />

      <button type="button" class="home__logout" title="退出登录" @click="logout">
        退出
      </button>

      <button
        type="button"
        class="home__panel-toggle"
        :aria-expanded="isPanelOpen"
        aria-controls="document-panel"
        @click="togglePanel"
      >
        📚 文档
      </button>
    </header>

    <div class="home__body">
      <aside
        id="document-panel"
        class="home__sidebar"
        :class="{ 'home__sidebar--open': isPanelOpen }"
        aria-label="文档面板"
      >
        <DocumentPanel />
      </aside>

      <main class="home__chat">
        <ChatBox />
      </main>
    </div>

    <div v-if="isPanelOpen" class="home__mask" @click="closePanel" />
  </div>
</template>

<style scoped>
.home {
  display: flex;
  flex-direction: column;
  height: 100%;
  background-color: var(--color-bg);
}

.home__header {
  display: flex;
  flex: none;
  align-items: center;
  gap: 16px;
  height: 56px;
  padding: 0 20px;
  border-bottom: 1px solid var(--color-border);
  background-color: var(--color-surface);
}

.home__brand {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
}

.home__title {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  letter-spacing: 0.2px;
  white-space: nowrap;
}

.home__subtitle {
  margin: 0;
  overflow: hidden;
  font-size: 12px;
  color: var(--color-text-muted);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.home__paths {
  margin-left: auto;
}

.home__logout {
  flex: none;
  padding: 5px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: transparent;
  color: var(--color-text-muted);
  font-size: 12px;
  transition:
    color 0.15s ease,
    border-color 0.15s ease;
}

.home__logout:hover {
  border-color: rgba(248, 113, 113, 0.5);
  color: var(--color-danger);
}

.home__panel-toggle {
  display: none;
  flex: none;
  padding: 6px 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-surface-2);
  font-size: 12px;
}

.home__panel-toggle:hover {
  border-color: var(--color-accent);
  color: var(--color-accent);
}

.home__body {
  display: flex;
  flex: 1;
  min-height: 0;
}

.home__sidebar {
  display: flex;
  flex: none;
  flex-direction: column;
  width: 320px;
  min-height: 0;
  border-right: 1px solid var(--color-border);
  background-color: var(--color-surface);
}

.home__chat {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}

.home__mask {
  display: none;
}

@media (max-width: 767px) {
  .home__header {
    height: auto;
    padding: 10px 12px;
    flex-wrap: wrap;
    gap: 8px;
  }

  .home__subtitle {
    display: none;
  }

  .home__paths {
    margin-left: 0;
  }

  .home__panel-toggle {
    display: inline-flex;
    margin-left: auto;
  }

  .home__sidebar {
    position: fixed;
    top: 0;
    bottom: 0;
    left: 0;
    z-index: 30;
    width: min(320px, 86vw);
    border-right: 1px solid var(--color-border);
    box-shadow: 2px 0 16px rgba(0, 0, 0, 0.45);
    transform: translateX(-100%);
    transition: transform 0.2s ease;
  }

  .home__sidebar--open {
    transform: translateX(0);
  }

  .home__mask {
    display: block;
    position: fixed;
    inset: 0;
    z-index: 20;
    background-color: rgba(0, 0, 0, 0.5);
  }
}
</style>
