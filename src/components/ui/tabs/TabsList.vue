<script setup lang="ts">
import { reactiveOmit } from '@vueuse/core'
import { TabsList } from 'reka-ui'
import { type TabsListProps } from 'reka-ui'
import { type HTMLAttributes } from 'vue'
import { cn } from 'utils/cn'

const props = defineProps<TabsListProps & { class?: HTMLAttributes['class'] }>()
const delegatedProps = reactiveOmit(props, 'class')
</script>

<template>
  <TabsList
    v-bind="delegatedProps"
    :class="
      cn(
        'mm-glass-light flex h-10 w-full items-center gap-1 rounded-mm-ctl border border-mm-fg/10 p-1 text-mm-muted-fg',
        props.class,
      )
    "
  >
    <slot />
  </TabsList>
</template>
