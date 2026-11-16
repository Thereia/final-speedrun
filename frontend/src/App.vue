<script setup lang="ts">
import { useAuthStore } from './stores/auth'
import Home from './views/Home.vue'
import LoginPage from './views/LoginPage.vue'

const auth = useAuthStore()
</script>

<template>
  <LoginPage v-if="!auth.isLoggedIn" />
  <Home v-else />
</template>
