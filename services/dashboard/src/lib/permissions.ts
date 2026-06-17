/**
 * Canonical permission catalogue for the dashboard UI.
 *
 * Must stay in sync with the auth service (users_store.PERMISSIONS) and the
 * gateway enforcement (require_permission). View access is always implicit;
 * these scopes gate mutating actions only.
 */

export type Permission =
  | 'studies:deliver'
  | 'studies:restore'
  | 'studies:review'
  | 'destinations:create'
  | 'destinations:edit'
  | 'destinations:delete'
  | 'profiles:create'
  | 'profiles:edit'
  | 'profiles:delete'
  | 'routing:create'
  | 'routing:edit'
  | 'routing:delete'
  | 'config:edit'
  | 'users:create'
  | 'users:edit'
  | 'users:delete';

export interface PermissionItem {
  scope: Permission;
  label: string;
}

export interface PermissionGroup {
  area: string;
  description: string;
  items: PermissionItem[];
}

export const PERMISSION_GROUPS: PermissionGroup[] = [
  {
    area: 'Studies & Pipeline',
    description: 'Act on studies moving through the pipeline',
    items: [
      { scope: 'studies:deliver', label: 'Deliver to PACS' },
      { scope: 'studies:restore', label: 'Restore / re-identify' },
      { scope: 'studies:review', label: 'Review (unblock / approve / reject)' },
    ],
  },
  {
    area: 'AI Destinations',
    description: 'Manage AI vendor endpoints',
    items: [
      { scope: 'destinations:create', label: 'Create destination' },
      { scope: 'destinations:edit', label: 'Edit / test destination' },
      { scope: 'destinations:delete', label: 'Delete destination' },
    ],
  },
  {
    area: 'Anonymisation Profiles',
    description: 'Manage de-identification presets',
    items: [
      { scope: 'profiles:create', label: 'Create / clone profile' },
      { scope: 'profiles:edit', label: 'Edit profile' },
      { scope: 'profiles:delete', label: 'Delete profile' },
    ],
  },
  {
    area: 'Routing Rules',
    description: 'Manage how studies route to AI vendors',
    items: [
      { scope: 'routing:create', label: 'Create rule' },
      { scope: 'routing:edit', label: 'Edit / reorder rule' },
      { scope: 'routing:delete', label: 'Delete rule' },
    ],
  },
  {
    area: 'Configuration',
    description: 'System-wide delivery settings',
    items: [
      { scope: 'config:edit', label: 'Edit configuration' },
    ],
  },
  {
    area: 'Users & Access',
    description: 'Manage who can access the platform',
    items: [
      { scope: 'users:create', label: 'Create users' },
      { scope: 'users:edit', label: 'Edit users & permissions' },
      { scope: 'users:delete', label: 'Remove users' },
    ],
  },
];

export const ALL_PERMISSIONS: Permission[] = PERMISSION_GROUPS.flatMap((g) =>
  g.items.map((i) => i.scope),
);

export const USER_MGMT_PERMISSIONS: Permission[] = ['users:create', 'users:edit', 'users:delete'];

/** Short human label for a single scope (used in tables/badges). */
export function permissionLabel(scope: string): string {
  for (const g of PERMISSION_GROUPS) {
    const item = g.items.find((i) => i.scope === scope);
    if (item) return item.label;
  }
  return scope;
}
