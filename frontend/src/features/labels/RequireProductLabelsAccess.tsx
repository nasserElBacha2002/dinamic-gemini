import type { ReactNode } from 'react';
import { Navigate } from 'react-router-dom';
import { Box, Typography } from '@mui/material';
import { useTranslation } from 'react-i18next';
import { ROUTE_LABELS_PORTAL, ROUTE_LOGIN } from '../../constants/appRoutes';
import { canIssueProductLabels } from '../auth/capabilities';
import { useAuth } from '../auth';

function buildLoginRedirect(): string {
  const next = encodeURIComponent(ROUTE_LABELS_PORTAL);
  return `${ROUTE_LOGIN}?next=${next}`;
}

export default function RequireProductLabelsAccess({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const { user, initialized } = useAuth();

  if (!initialized) {
    return null;
  }

  if (!user) {
    return <Navigate to={buildLoginRedirect()} replace />;
  }

  if (!canIssueProductLabels(user)) {
    return (
      <Box minHeight="100vh" display="flex" alignItems="center" justifyContent="center" px={2}>
        <Typography variant="h6" color="error" textAlign="center">
          {t('labels_portal.forbidden')}
        </Typography>
      </Box>
    );
  }

  return <>{children}</>;
}