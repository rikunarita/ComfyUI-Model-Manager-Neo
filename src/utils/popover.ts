/** Shared surface classes for teleported popover content (dropdown / tooltip).
 *
 * Both wrappers render through a portal outside the manager's DOM subtree, so
 * they carry the same glass material, scope marker, z-index and border. Keeping
 * the common string in one place prevents the two wrappers from drifting.
 */
export const POPOVER_SURFACE_CLASS =
  'mm-glass-light mm-scope z-(--mm-z-popover) overflow-hidden rounded-mm-ctl border border-mm-border shadow-mm-2'
