import { useMemo, useState, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControl,
  InputLabel,
  MenuItem,
  Select,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';
import PageHeader from '../components/shell/PageHeader';
import { DataTable, LoadingBlock, ErrorAlert } from '../components/ui';
import type { DataTableColumn } from '../components/ui/DataTable';
import {
  createLabelPortalAccount,
  createLabelPortalUser,
  fetchLabelPortalDirectory,
  updateLabelPortalUser,
  type LabelPortalUser,
} from '../api/labelPortalAdminApi';
import { queryKeys } from '../api/queryKeys';

export default function AdminLabelPortalUsersPage() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const directoryQuery = useQuery({
    queryKey: queryKeys.admin.labelPortalDirectory(),
    queryFn: fetchLabelPortalDirectory,
  });

  const [accountDialogOpen, setAccountDialogOpen] = useState(false);
  const [userDialogOpen, setUserDialogOpen] = useState(false);
  const [accountName, setAccountName] = useState('');
  const [newUser, setNewUser] = useState({
    account_id: '',
    username: '',
    password: '',
    full_name: '',
  });

  const accountsById = useMemo(() => {
    const map = new Map<string, string>();
    for (const a of directoryQuery.data?.accounts ?? []) {
      map.set(a.id, a.name);
    }
    return map;
  }, [directoryQuery.data?.accounts]);

  const createAccountMut = useMutation({
    mutationFn: () => createLabelPortalAccount(accountName.trim()),
    onSuccess: async () => {
      setAccountDialogOpen(false);
      setAccountName('');
      await queryClient.invalidateQueries({ queryKey: queryKeys.admin.labelPortalDirectory() });
    },
  });

  const createUserMut = useMutation({
    mutationFn: () =>
      createLabelPortalUser({
        account_id: newUser.account_id,
        username: newUser.username.trim(),
        password: newUser.password,
        full_name: newUser.full_name.trim() || null,
      }),
    onSuccess: async () => {
      setUserDialogOpen(false);
      setNewUser({ account_id: '', username: '', password: '', full_name: '' });
      await queryClient.invalidateQueries({ queryKey: queryKeys.admin.labelPortalDirectory() });
    },
  });

  const toggleActiveMut = useMutation({
    mutationFn: (args: { userId: string; is_active: boolean; full_name: string | null }) =>
      updateLabelPortalUser(args.userId, { is_active: args.is_active, full_name: args.full_name }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: queryKeys.admin.labelPortalDirectory() });
    },
  });

  const renderToggleButton = (u: LabelPortalUser): ReactNode => (
    <Button
      size="small"
      onClick={() =>
        toggleActiveMut.mutate({
          userId: u.id,
          is_active: !u.is_active,
          full_name: u.full_name,
        })
      }
      disabled={toggleActiveMut.isPending}
    >
      {u.is_active ? t('label_portal_admin.disable') : t('label_portal_admin.enable')}
    </Button>
  );

  const columns = useMemo<DataTableColumn<LabelPortalUser>[]>(
    () => [
      {
        id: 'user',
        label: t('label_portal_admin.col_user'),
        cell: (u) => (
          <>
            <Typography variant="body2" fontWeight={600}>
              {u.username}
            </Typography>
            {u.full_name ? (
              <Typography variant="caption" color="text.secondary">
                {u.full_name}
              </Typography>
            ) : null}
          </>
        ),
      },
      {
        id: 'account',
        label: t('label_portal_admin.col_account'),
        cell: (u) => accountsById.get(u.account_id) ?? u.account_id,
      },
      {
        id: 'status',
        label: t('label_portal_admin.col_status'),
        cell: (u) =>
          u.is_active ? t('label_portal_admin.status_active') : t('label_portal_admin.status_inactive'),
      },
      {
        id: 'actions',
        label: t('label_portal_admin.col_actions'),
        align: 'right',
        cell: (u) => renderToggleButton(u),
      },
    ],
    [accountsById, t, toggleActiveMut.isPending]
  );

  return (
    <Box>
      <PageHeader title={t('label_portal_admin.title')} subtitle={t('label_portal_admin.subtitle')} />
      <Stack direction="row" spacing={1} sx={{ mb: 2 }}>
        <Button variant="contained" onClick={() => setAccountDialogOpen(true)}>
          {t('label_portal_admin.new_account')}
        </Button>
        <Button variant="outlined" onClick={() => setUserDialogOpen(true)}>
          {t('label_portal_admin.new_user')}
        </Button>
      </Stack>

      {directoryQuery.isLoading ? <LoadingBlock message={t('common.loading')} /> : null}
      {directoryQuery.isError ? (
        <ErrorAlert error={directoryQuery.error} message={t('label_portal_admin.load_error')} />
      ) : null}

      {directoryQuery.data ? (
        <DataTable<LabelPortalUser>
          rows={directoryQuery.data.users}
          rowKey={(u) => u.id}
          columns={columns}
          size="small"
          mobile={{
            mode: 'card',
            title: (u) => u.username,
            subtitle: (u) => u.full_name,
            status: (u) =>
              u.is_active ? t('label_portal_admin.status_active') : t('label_portal_admin.status_inactive'),
            primaryAction: renderToggleButton,
            fields: [
              {
                id: 'account',
                label: t('label_portal_admin.col_account'),
                value: (u) => accountsById.get(u.account_id) ?? u.account_id,
              },
            ],
          }}
          emptyState={{ message: t('label_portal_admin.empty_users') }}
        />
      ) : null}

      <Dialog open={accountDialogOpen} onClose={() => setAccountDialogOpen(false)} fullWidth maxWidth="sm">
        <DialogTitle>{t('label_portal_admin.new_account')}</DialogTitle>
        <DialogContent>
          <TextField
            autoFocus
            margin="dense"
            fullWidth
            label={t('label_portal_admin.account_name')}
            value={accountName}
            onChange={(e) => setAccountName(e.target.value)}
          />
          {createAccountMut.isError ? (
            <Alert severity="error" sx={{ mt: 1 }}>
              {t('label_portal_admin.save_error')}
            </Alert>
          ) : null}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setAccountDialogOpen(false)}>{t('common.cancel')}</Button>
          <Button
            variant="contained"
            disabled={!accountName.trim() || createAccountMut.isPending}
            onClick={() => createAccountMut.mutate()}
          >
            {t('common.save')}
          </Button>
        </DialogActions>
      </Dialog>

      <Dialog open={userDialogOpen} onClose={() => setUserDialogOpen(false)} fullWidth maxWidth="sm">
        <DialogTitle>{t('label_portal_admin.new_user')}</DialogTitle>
        <DialogContent>
          <Stack spacing={2} sx={{ pt: 1 }}>
            <FormControl fullWidth size="small">
              <InputLabel id="lp-account-label">{t('label_portal_admin.col_account')}</InputLabel>
              <Select
                labelId="lp-account-label"
                label={t('label_portal_admin.col_account')}
                value={newUser.account_id}
                onChange={(e) => setNewUser((s) => ({ ...s, account_id: e.target.value }))}
              >
                {(directoryQuery.data?.accounts ?? []).map((a) => (
                  <MenuItem key={a.id} value={a.id}>
                    {a.name}
                  </MenuItem>
                ))}
              </Select>
            </FormControl>
            <TextField
              label={t('label_portal_admin.username')}
              value={newUser.username}
              onChange={(e) => setNewUser((s) => ({ ...s, username: e.target.value }))}
              fullWidth
            />
            <TextField
              label={t('label_portal_admin.password')}
              type="password"
              value={newUser.password}
              onChange={(e) => setNewUser((s) => ({ ...s, password: e.target.value }))}
              fullWidth
            />
            <TextField
              label={t('label_portal_admin.full_name')}
              value={newUser.full_name}
              onChange={(e) => setNewUser((s) => ({ ...s, full_name: e.target.value }))}
              fullWidth
            />
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setUserDialogOpen(false)}>{t('common.cancel')}</Button>
          <Button
            variant="contained"
            disabled={
              !newUser.account_id ||
              !newUser.username.trim() ||
              newUser.password.length < 8 ||
              createUserMut.isPending
            }
            onClick={() => createUserMut.mutate()}
          >
            {t('common.save')}
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
}