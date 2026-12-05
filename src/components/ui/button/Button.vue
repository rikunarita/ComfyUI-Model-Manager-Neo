<script lang="ts">
import { cva } from 'class-variance-authority'
import { type VariantProps } from 'class-variance-authority'
import { Primitive } from 'reka-ui'
import { type PrimitiveProps } from 'reka-ui'
import { type HTMLAttributes } from 'vue'
import { cn } from 'utils/cn'

export const buttonVariants = cva(
  // NOTE: `active:scale-[0.97]` must stay an arbitrary value — bare `scale-0.97`
  // is NOT a valid Tailwind v4 utility (bare scale values are percentages) and
  // would silently compile to nothing, killing the press animation.
  // eslint-disable-next-line tailwindcss/no-unnecessary-arbitrary-value
  "mm-button mm-transition mm-liquid-control inline-flex shrink-0 items-center justify-center gap-2 rounded-mm-ctl text-sm font-medium whitespace-nowrap hover:-translate-y-px focus-visible:ring-2 focus-visible:ring-mm-ring focus-visible:outline-none active:translate-y-0 active:scale-[0.97] disabled:pointer-events-none disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
  {
    variants: {
      variant: {
        /* Visual variants are rendered by the host-isolated material rules in style.css. */
        default: '',
        destructive: '',
        outline: '',
        secondary: '',
        ghost: '',
        link: '',
      },
      size: {
        default: 'h-9 px-4 py-2 has-[>svg]:px-3',
        xs: "h-6 gap-1 rounded-mm-ctl px-2 text-xs has-[>svg]:px-1.5 [&_svg:not([class*='size-'])]:size-3",
        sm: 'h-8 gap-1.5 rounded-mm-ctl px-3 has-[>svg]:px-2.5',
        lg: 'h-10 rounded-mm-ctl px-6 has-[>svg]:px-4',
        icon: 'size-9',
        'icon-xs': "size-6 rounded-mm-ctl [&_svg:not([class*='size-'])]:size-3",
        'icon-sm': 'size-8',
        'icon-lg': 'size-10',
        /*
         * CHROME ICON BUTTONS: the dialog top bar (layout / hidden-files /
         * refresh / download / upload, maximize, close) renders at the exact
         * size of the model-detail action row - a 2.7rem square with size-5
         * icons, matching the ZipNN artwork's glass plate - so the two rows
         * of primary controls read as one family. Toolbars and the bulk bar
         * stay on the shared 36 px square that matches the 36 px inputs.
         */
        'icon-header': 'size-[2.7rem]',
      },
    },
    defaultVariants: {
      variant: 'default',
      size: 'default',
    },
  },
)

type ButtonVariants = VariantProps<typeof buttonVariants>
</script>

<script setup lang="ts">
interface Props extends PrimitiveProps {
  variant?: ButtonVariants['variant']
  size?: ButtonVariants['size']
  class?: HTMLAttributes['class']
  /**
   * Native button type.
   *
   * BUG FIX: this defaulted to the HTML built-in `"submit"`, which is not what
   * the PrimeVue Button this component replaced did — PrimeVue injects
   * `asAttrs: { type: 'button' }` for `as="BUTTON"`. Every icon button in
   * `ModelContent`'s `<form>` therefore submitted the form on click. The
   * visible casualty: pressing the pencil ("edit") in the model-detail dialog
   * set `editable = true` and then immediately ran the submit handler, which
   * saved and set `editable = false` again — the model editor could never be
   * opened, and the transient edit state wiped `formData.type` (the
   * "Directory" row vanished and any later save sent an empty type).
   */
  type?: 'button' | 'submit' | 'reset'
}

const props = withDefaults(defineProps<Props>(), {
  as: 'button',
  type: 'button',
})
</script>

<template>
  <Primitive
    :as="as"
    :as-child="asChild"
    :type="as === 'button' ? props.type : undefined"
    :class="cn(buttonVariants({ variant, size }), props.class)"
    :data-variant="variant"
    :data-size="size"
  >
    <slot />
  </Primitive>
</template>
