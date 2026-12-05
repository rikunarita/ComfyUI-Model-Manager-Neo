<template>
  <div class="flex flex-col gap-4 px-5 pb-5">
    <p class="text-sm text-mm-muted-fg">{{ $t('redownloadHint', { name }) }}</p>

    <div v-if="mode === 'latest'">
      <p class="text-sm text-mm-muted-fg">
        {{ $t('redownloadLatestDescription', { platform: platformLabel }) }}
      </p>
    </div>

    <div v-else-if="platform === 'civitai'" class="flex flex-col gap-2">
      <label class="text-sm font-medium" for="mm-civitai-version">{{ $t('selectVersion') }}</label>
      <select
        id="mm-civitai-version"
        v-model="selectedVersion"
        class="mm-liquid-control h-10 w-full rounded-mm-ctl border border-mm-border px-3 text-mm-fg"
        :disabled="loading"
      >
        <option v-for="version in versions" :key="version.id" :value="version.id">
          {{ version.name }}
        </option>
      </select>
    </div>

    <div v-else class="flex flex-col gap-2">
      <label for="mm-commit-hash" class="text-sm font-medium">{{ $t('commitHash') }}</label>
      <Input
        id="mm-commit-hash"
        v-model="commitHash"
        :placeholder="$t('commitHashPlaceholder')"
        spellcheck="false"
        maxlength="40"
        :disabled="loading"
      />
      <p class="text-xs" :class="commitValid ? 'text-mm-muted-fg' : 'text-mm-warning'">
        {{ $t('commitHashHint') }}
      </p>
    </div>

    <div v-if="loading" class="flex items-center gap-2 text-sm text-mm-muted-fg">
      <Loader2 class="size-4 animate-spin" /> {{ $t('resolving') }}
    </div>
    <div class="flex justify-end gap-2">
      <Button variant="secondary" @click="dialog.close()">{{ $t('cancel') }}</Button>
      <Button
        variant="destructive"
        :disabled="loading || (mode === 'revision' && !commitValid) || !targetVersion"
        @click="submit"
      >
        <Download class="size-4" /> {{ $t('redownloadStart') }}
      </Button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { Download, Loader2 } from '@lucide/vue'
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Button } from 'components/ui/button'
import { Input } from 'components/ui/input'
import { useDialog } from 'hooks/dialog'
import { useDownload } from 'hooks/download'
import { request } from 'hooks/request'
import { useToast } from 'hooks/toast'
import { type Model, type VersionModel } from 'types/typings'
import { previewUrlToFile } from 'utils/common'

const props = defineProps<{ model: Model; mode: 'latest' | 'revision' }>()
const { t } = useI18n()
const dialog = useDialog()
const { toast } = useToast()
const { refresh } = useDownload()
const platform = (props.model.modelPlatform ?? '').toLowerCase()
const platformLabel =
  platform === 'huggingface' ? 'Hugging Face' : platform === 'modelscope' ? 'ModelScope' : 'CivitAI'
const name = `${props.model.subFolder ? `${props.model.subFolder}/` : ''}${props.model.basename}${props.model.extension}`
const commitHash = ref('')
const commitValid = computed(() => /^[0-9a-fA-F]{40}$/.test(commitHash.value.trim()))
const loading = ref(false)
const candidates = ref<VersionModel[]>([])
const versions = computed(() => {
  const seen = new Set<string>()
  return candidates.value
    .filter(item => {
      const id = String(item.id)
      if (seen.has(id)) return false
      seen.add(id)
      return true
    })
    .map(item => ({ id: String(item.id), name: String(item.shortname || item.id) }))
})
const selectedVersion = ref('')
let loadGeneration = 0
const targetVersion = computed(() => {
  if (props.mode === 'latest') return candidates.value[0]
  if (platform === 'civitai')
    return candidates.value.find(item => String(item.id) === selectedVersion.value)
  return candidates.value[0]
})

const repoPage = (revision?: string) => {
  const url = new URL(props.model.modelPage!)
  if (platform === 'huggingface') {
    const marker = ['/blob/', '/tree/', '/resolve/'].find(part => url.pathname.includes(part))
    if (marker) url.pathname = url.pathname.slice(0, url.pathname.indexOf(marker))
    if (revision) url.pathname = `${url.pathname.replace(/\/$/, '')}/blob/${revision}`
  } else if (platform === 'modelscope') {
    if (revision) url.searchParams.set('revision', revision)
    else url.searchParams.delete('revision')
  } else if (platform === 'civitai') {
    url.searchParams.delete('modelVersionId')
  }
  return url.toString()
}

const loadVersions = async () => {
  const generation = ++loadGeneration
  loading.value = true
  candidates.value = []
  try {
    let url = repoPage(props.mode === 'latest' ? undefined : commitHash.value.trim())
    if (props.mode === 'revision' && platform === 'civitai') url = repoPage()
    const items = (await request(
      `/model-info?model-page=${encodeURIComponent(url)}`,
    )) as VersionModel[]
    if (generation !== loadGeneration) return
    const filename = `${props.model.basename}${props.model.extension}`
    candidates.value = items.filter(item => {
      const remote = `${item.basename}${item.extension}`
      if (remote !== filename) return false
      // Prefer the same repository sub-path when the hub returned duplicates.
      const samePath = !props.model.subFolder || item.subFolder === props.model.subFolder
      return samePath || !items.some(other => `${other.basename}${other.extension}` === filename)
    })
    if (props.mode === 'revision' && platform === 'civitai')
      selectedVersion.value = versions.value[0]?.id ?? ''
    if (!candidates.value.length) throw new Error(t('redownloadNoFile'))
  } catch (error) {
    if (generation === loadGeneration) {
      toast.add({
        severity: 'error',
        summary: t('error'),
        detail: (error as Error).message,
        life: 12000,
      })
    }
  } finally {
    if (generation === loadGeneration) loading.value = false
  }
}

const submit = async () => {
  const item = targetVersion.value
  if (!item) return
  loading.value = true
  try {
    const payload: VersionModel = {
      ...item,
      type: props.model.type,
      pathIndex: props.model.pathIndex,
      subFolder: props.model.subFolder,
      basename: props.model.basename,
      extension: props.model.extension,
      sizeBytes: item.sizeBytes || props.model.sizeBytes,
      replaceExisting: true,
      requireCommit: props.mode === 'revision' && platform !== 'civitai',
    }
    const formData = new FormData()
    for (const [key, value] of Object.entries(payload)) {
      if (value == null) continue
      if (key === 'preview') {
        const gallery = Array.isArray(value) ? value : [value]
        for (let i = 0; i < gallery.length; i++) {
          const field = i === 0 ? 'previewFile' : `previewFile${i + 1}`
          const file = await previewUrlToFile(gallery[i]).catch(() => null)
          formData.append(field, file ?? gallery[i])
        }
      } else {
        formData.append(key, typeof value === 'object' ? JSON.stringify(value) : String(value))
      }
    }
    formData.set('fullname', `${payload.basename}${payload.extension}`)
    formData.set('replaceExisting', 'true')
    await request('/model', { method: 'POST', body: formData })
    await refresh()
    dialog.close()
    toast.add({ severity: 'success', summary: t('redownloadStarted'), life: 5000 })
  } catch (error) {
    toast.add({
      severity: 'error',
      summary: t('error'),
      detail: (error as Error).message,
      life: 12000,
    })
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  if (props.mode === 'revision' && platform !== 'civitai') return
  void loadVersions()
})

watch(
  () => [props.mode, platform, commitHash.value.trim()] as const,
  ([mode, currentPlatform, hash]) => {
    if (mode !== 'revision' || currentPlatform === 'civitai' || !/^[0-9a-fA-F]{40}$/.test(hash))
      return
    void loadVersions()
  },
  { immediate: true },
)
</script>
