import { useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Avatar,
  Box,
  Button,
  Container,
  FormControl,
  InputLabel,
  MenuItem,
  Paper,
  Select,
  Typography,
} from '@mui/material';
import LogoutIcon from '@mui/icons-material/Logout';
import { useTranslation } from 'react-i18next';
import { ErrorAlert, LoadingBlock } from '../components/ui';
import RequireProductLabelsAccess from '../features/labels/RequireProductLabelsAccess';
import LabelsPortalClientGenerator from '../features/labels/LabelsPortalClientGenerator';
import { useAuth } from '../features/auth';
import { isLabelPortalDbUser, isLabelPortalOnlyUser } from '../features/auth/capabilities';
import { useClient, useClientSuppliers, useClients } from '../hooks';

function LabelsPortalRobotsNoIndex() {
  useEffect(() => {
    let meta = document.querySelector<HTMLMetaElement>('meta[name="robots"]');
    const created = !meta;
    if (!meta) {
      meta = document.createElement('meta');
      meta.setAttribute('name', 'robots');
      document.head.appendChild(meta);
    }
    const previous = meta.getAttribute('content');
    meta.setAttribute('content', 'noindex, nofollow');
    return () => {
      if (created) {
        meta?.remove();
      } else if (previous) {
        meta?.setAttribute('content', previous);
      } else {
        meta?.removeAttribute('content');
      }
    };
  }, []);
  return null;
}

function LabelsPortalBody() {
  const { t } = useTranslation();
  const { user, logout } = useAuth();

  const jwtAccountId = (user?.client_id ?? '').trim();
  const portalDbUser = isLabelPortalDbUser(user);
  const isLegacyEnvPortal = isLabelPortalOnlyUser(user) && !portalDbUser && Boolean(jwtAccountId);
  const isScopedClient = portalDbUser || isLegacyEnvPortal;

  const clientsQuery = useClients({ page: 1, page_size: 200 }, { enabled: !isScopedClient });
  const clientItems = clientsQuery.data?.items ?? [];

  const [selectedClientId, setSelectedClientId] = useState('');

  const effectiveClientId = isScopedClient ? jwtAccountId : selectedClientId.trim();

  useEffect(() => {
    if (isScopedClient) return;
    if (!selectedClientId && clientItems.length > 0) {
      setSelectedClientId(clientItems[0].id);
    }
  }, [clientItems, isScopedClient, selectedClientId]);

  const clientQuery = useClient(effectiveClientId || undefined, {
    enabled: Boolean(effectiveClientId) && !portalDbUser,
  });

  const suppliersQuery = useClientSuppliers(effectiveClientId || undefined, undefined, {
    enabled: Boolean(effectiveClientId) && !portalDbUser,
  });

  const clientName = useMemo(() => {
    if (portalDbUser) {
      return (user?.account_name ?? '').trim() || t('labels_portal.client_assigned');
    }
    if (clientQuery.data?.name) return clientQuery.data.name;
    if (isScopedClient) return t('labels_portal.client_assigned');
    return '';
  }, [clientQuery.data?.name, isScopedClient, portalDbUser, t, user?.account_name]);

  return (
    <Box minHeight="100vh" bgcolor="background.default" py={{ xs: 2, md: 4 }}>
      <LabelsPortalRobotsNoIndex />
      <Container maxWidth="lg">
        <Paper elevation={2} sx={{ p: { xs: 2, md: 4 } }}>
          <Box
            display="flex"
            flexDirection={{ xs: 'column', sm: 'row' }}
            justifyContent="space-between"
            alignItems={{ xs: 'flex-start', sm: 'center' }}
            gap={2}
            mb={3}
          >
            <Box display="flex" alignItems="center" gap={2}>
              <Avatar sx={{ bgcolor: 'primary.main', fontWeight: 700 }}>DS</Avatar>
              <Box>
                <Typography variant="overline" color="text.secondary" sx={{ letterSpacing: 1.2 }}>
                  {t('auth.product_label')}
                </Typography>
                <Typography variant="h5" component="h1">
                  {t('labels_portal.title')}
                </Typography>
              </Box>
            </Box>
            <Button
              variant="outlined"
              startIcon={<LogoutIcon />}
              onClick={() => logout()}
              size="small"
            >
              {t('common.logout')}
            </Button>
          </Box>

          <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
            {t('clients.labels.helper_not_saved')}
          </Typography>

          {!isScopedClient ? (
            <FormControl fullWidth size="small" sx={{ mb: 2, maxWidth: 480 }}>
              <InputLabel id="labels-portal-client-label">{t('labels_portal.client_select')}</InputLabel>
              <Select
                labelId="labels-portal-client-label"
                label={t('labels_portal.client_select')}
                value={selectedClientId}
                onChange={(e) => setSelectedClientId(e.target.value)}
                disabled={clientsQuery.isLoading || clientItems.length === 0}
              >
                {clientItems.map((c) => (
                  <MenuItem key={c.id} value={c.id}>
                    {c.name}
                  </MenuItem>
                ))}
              </Select>
            </FormControl>
          ) : (
            <Alert severity="info" sx={{ mb: 2 }}>
              {t('labels_portal.client_assigned_name', {
                name: clientQuery.data?.name ?? user?.username ?? '—',
              })}
            </Alert>
          )}

          {clientsQuery.isError && !isScopedClient ? (
            <ErrorAlert
              error={clientsQuery.error}
              message={t('labels_portal.clients_load_error')}
              onRetry={() => clientsQuery.refetch()}
              retryLabel={t('common.retry')}
            />
          ) : null}

          {!effectiveClientId ? (
            <LoadingBlock message={t('common.loading')} />
          ) : portalDbUser ? (
            <LabelsPortalClientGenerator
              key={effectiveClientId}
              clientId={effectiveClientId}
              clientName={clientName}
              suppliers={[]}
              suppliersLoading={false}
              portalMint
            />
          ) : clientQuery.isLoading ? (
            <LoadingBlock message={t('clients.detail.loading')} />
          ) : clientQuery.isError ? (
            <ErrorAlert
              error={clientQuery.error}
              message={t('clients.detail.error')}
              onRetry={() => clientQuery.refetch()}
              retryLabel={t('common.retry')}
            />
          ) : (
            <LabelsPortalClientGenerator
              key={effectiveClientId}
              clientId={effectiveClientId}
              clientName={clientName}
              suppliers={suppliersQuery.data?.items ?? []}
              suppliersLoading={suppliersQuery.isLoading}
            />
          )}

          {isLabelPortalOnlyUser(user) ? (
            <Typography variant="caption" color="text.secondary" display="block" sx={{ mt: 3 }}>
              {t('labels_portal.portal_only_hint')}
            </Typography>
          ) : null}
        </Paper>
      </Container>
    </Box>
  );
}

export default function LabelsPortalPage() {
  return (
    <RequireProductLabelsAccess>
      <LabelsPortalBody />
    </RequireProductLabelsAccess>
  );
}