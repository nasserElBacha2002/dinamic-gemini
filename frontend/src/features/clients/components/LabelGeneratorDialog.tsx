import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { Button } from '@mui/material';
import type { ClientSupplier } from '../../../api/types';
import BaseDialog from '../../../components/ui/BaseDialog';
import LabelGeneratorPanel from './LabelGeneratorPanel';
import { LabelPrintPortal } from './LabelPrintSheet';
import { useLabelGenerator } from './useLabelGenerator';

export interface LabelGeneratorDialogProps {
  open: boolean;
  onClose: () => void;
  clientId: string;
  clientName: string;
  suppliers: ClientSupplier[];
  suppliersLoading?: boolean;
}

export default function LabelGeneratorDialog({
  open,
  onClose,
  clientId,
  clientName,
  suppliers,
  suppliersLoading = false,
}: LabelGeneratorDialogProps) {
  const { t } = useTranslation();

  const supplierOptions = useMemo(
    () => suppliers.map((s) => ({ id: s.id, name: s.name })),
    [suppliers]
  );

  const controller = useLabelGenerator({
    clientId,
    clientName,
    supplierOptions,
    t,
    printActive: open,
  });

  const handleClose = () => {
    controller.resetForClose();
    onClose();
  };

  return (
    <>
      <BaseDialog
        open={open}
        onClose={handleClose}
        title={t('clients.labels.dialog_title')}
        subtitle={t('clients.labels.helper_not_saved')}
        maxWidth="lg"
        actions={
          <>
            <Button onClick={handleClose}>{t('common.cancel')}</Button>
            <Button onClick={controller.handleClear}>{t('clients.labels.clear')}</Button>
            {controller.canReprint ? (
              <Button variant="outlined" onClick={() => controller.handleReprint()} disabled={controller.issuing}>
                {t('clients.labels.reprint', { defaultValue: 'Reimprimir' })}
              </Button>
            ) : null}
            <Button
              variant="contained"
              onClick={() => void controller.handlePrint()}
              disabled={!controller.canPrint || controller.issuing}
            >
              {controller.issuing
                ? t('common.loading', { defaultValue: 'Cargando…' })
                : t('clients.labels.print')}
            </Button>
          </>
        }
      >
        <LabelGeneratorPanel
          controller={controller}
          suppliers={suppliers}
          suppliersLoading={suppliersLoading}
        />
      </BaseDialog>
      {open && controller.showPrintPortal ? (
        <LabelPrintPortal data={controller.sheetData} />
      ) : null}
    </>
  );
}