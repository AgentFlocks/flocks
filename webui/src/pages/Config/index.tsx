import { UserCog } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import PageHeader from '@/components/common/PageHeader';
import AdminUsersPage from '@/pages/AdminUsers';
import ExtensionSlot from '@/components/extensions/ExtensionSlot';
import AccessDefaults from '@/components/pluginAccess/AccessDefaults';
import GroupsPanel from '@/components/pluginAccess/GroupsPanel';
import { usePluginAccessStatus } from '@/hooks/usePluginAccessStatus';

/**
 * 账号管理. A private build that manages more accounts than the signed-in one
 * draws the whole page itself (its header carries its own actions); without
 * one this is the signed-in account and its password.
 */
export default function ConfigPage() {
  return (
    <ExtensionSlot name="settings.account">
      <OwnAccountPage />
    </ExtensionSlot>
  );
}

function OwnAccountPage() {
  const { t } = useTranslation('auth');
  const access = usePluginAccessStatus();

  return (
    <div className="space-y-6">
      <PageHeader
        title={t('admin.pageTitle')}
        description={t('admin.pageDescription')}
        icon={<UserCog className="w-8 h-8" />}
      />

      <div className="bg-white rounded-xl border border-gray-200 p-6">
        <AdminUsersPage />
      </div>

      {/* With the plugin rules on (several accounts), an admin manages the user groups here, and the
          plugin defaults a private build puts in 安全配置. */}
      {access?.enabled && access.isAdmin && (
        <>
          <div className="bg-white rounded-xl border border-gray-200 p-6">
            <GroupsPanel isAdmin />
          </div>
          <AccessDefaults />
        </>
      )}
    </div>
  );
}
