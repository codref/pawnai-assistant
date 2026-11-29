<script setup lang="ts">
// The main route: the HUD plus what later features hang on it (settings button,
// REC chip, the orb's recording ring).
import { useRouter } from "vue-router";
import RecChip from "@/components/RecChip.vue";
import RecorderRing from "@/components/RecorderRing.vue";
import HudPage from "./HudPage.vue";

const router = useRouter();
</script>

<template>
  <HudPage>
    <template #nav>
      <button type="button" class="hud-btn" @click="router.push('/settings')">Settings<kbd>S</kbd></button>
    </template>
    <template #chips><RecChip /></template>
    <template #rings><RecorderRing /></template>
  </HudPage>
</template>
