import { useState, useEffect } from 'react';
import {
  Box,
  Typography,
  Paper,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  IconButton,
  Chip,
  Button,
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  TextField,
  FormControlLabel,
  Switch,
  LinearProgress,
  Tooltip,
  Alert,
  Grid,
  Card,
  CardContent,
} from '@mui/material';
import {
  Edit as EditIcon,
  Delete as DeleteIcon,
  NavigateBefore as PreviousPageIcon,
  NavigateNext as NextPageIcon,
  Info as InfoIcon,
  Block as BlockIcon,
  CheckCircle as CheckCircleIcon,
  Refresh as RefreshIcon,
  PersonAdd as PersonAddIcon,
  Storage as StorageIcon,
  Group as GroupIcon,
  VideoLibrary as VideoLibraryIcon,
  Warning as WarningIcon,
} from '@mui/icons-material';
import { useTranslation } from 'react-i18next';
import { formatDate, formatDateTime } from '../utils/formatDate';
import api from '../api/client';
import ConfirmDialog from '../components/ConfirmDialog';
import { localizePasswordError } from '../utils/passwordErrors';

interface User {
  id: number;
  username: string;
  email: string;
  is_admin: boolean;
  is_active: boolean;
  storage_quota_gb: number;
  storage_used_gb: number;
  storage_percent_used: number;
  max_channels: number;
  max_playlists: number;
  date_joined: string;
  last_login: string | null;
  user_notes: string;
  stats: {
    total_channels: number;
    total_playlists: number;
    total_audio_files: number;
  };
}

const EDITABLE_ACCOUNT_FIELDS = [
  'is_admin',
  'is_active',
  'storage_quota_gb',
  'max_channels',
  'max_playlists',
  'user_notes',
] as const;

const DEFAULT_ACCOUNT_OPTIONS = {
  is_admin: false,
  is_active: true,
  storage_quota_gb: 50,
  max_channels: 50,
  max_playlists: 100,
  user_notes: '',
};

const NEW_USER = {
  username: '',
  email: '',
  password: '',
  password_confirm: '',
  ...DEFAULT_ACCOUNT_OPTIONS,
};

const FIRST_PAGE = 1;
const PAGE_NOT_FOUND_STATUS = 404;

interface SystemStats {
  users: {
    total: number;
    active: number;
    admin: number;
  };
  content: {
    channels: number;
    playlists: number;
    audio_files: number;
  };
  storage: {
    used_gb: number;
    quota_gb: number;
  };
}

const AdminUsersPage = () => {
  const { t } = useTranslation();
  const [users, setUsers] = useState<User[]>([]);
  const [page, setPage] = useState(FIRST_PAGE);
  const [totalUsers, setTotalUsers] = useState(0);
  const [hasPreviousPage, setHasPreviousPage] = useState(false);
  const [hasNextPage, setHasNextPage] = useState(false);
  const [systemStats, setSystemStats] = useState<SystemStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [cleanupIncomplete, setCleanupIncomplete] = useState(false);
  const [success, setSuccess] = useState('');
  const [editDialogOpen, setEditDialogOpen] = useState(false);
  const [selectedUser, setSelectedUser] = useState<User | null>(null);
  const [resetStatus, setResetStatus] = useState<'idle' | 'confirming' | 'pending' | 'success' | 'error'>('idle');
  const [userDetailsOpen, setUserDetailsOpen] = useState(false);
  const [deleteConfirmOpen, setDeleteConfirmOpen] = useState(false);
  const [deleteConfirmText, setDeleteConfirmText] = useState('');

  const [editDraft, setEditDraft] = useState(DEFAULT_ACCOUNT_OPTIONS);
  const [createDraft, setCreateDraft] = useState<typeof NEW_USER | null>(null);
  // Keep controlled fields empty during the dialog's closing transition.
  const createForm = createDraft ?? NEW_USER;

  useEffect(() => {
    loadUsers();
    loadSystemStats();
  }, []);

  /** One page of accounts. The page shown changes only once the new one has arrived. */
  const loadUsers = async (wantedPage = page) => {
    try {
      setLoading(true);
      const response = await api.get('/user/admin/users/', { params: { page: wantedPage } });
      const listed = response.data.results || response.data;
      setUsers(listed);
      setPage(wantedPage);
      setTotalUsers(response.data.count ?? listed.length);
      setHasPreviousPage(Boolean(response.data.previous));
      setHasNextPage(Boolean(response.data.next));
      setError('');
    } catch (err: any) {
      const pageNoLongerExists = err.response?.status === PAGE_NOT_FOUND_STATUS && wantedPage > FIRST_PAGE;
      if (pageNoLongerExists) {
        // Its last account was deleted: the page before is now the last one.
        await loadUsers(wantedPage - 1);
        return;
      }
      setError(err.response?.data?.detail || t('adminUsers.errors.loadUsersFailed'));
    } finally {
      setLoading(false);
    }
  };

  const loadSystemStats = async () => {
    try {
      const response = await api.get('/user/admin/users/system_stats/');
      setSystemStats(response.data);
    } catch (err) {
      console.error('Failed to load system stats:', err);
    }
  };

  const handleCreateUser = async () => {
    if (!createDraft) return;
    try {
      await api.post('/user/admin/users/', createDraft);
      setSuccess(t('adminUsers.messages.userCreated'));
      // A late response must not discard a newer draft.
      setCreateDraft(current => current === createDraft ? null : current);
      loadUsers();
      loadSystemStats();
      setTimeout(() => setSuccess(''), 3000);
    } catch (err: any) {
      setError(localizePasswordError(err, t, 'adminUsers.errors.createUserFailed'));
    }
  };

  const handleUpdateUser = async () => {
    if (!selectedUser) return;
    
    try {
      const changedFields = EDITABLE_ACCOUNT_FIELDS.filter((field) => editDraft[field] !== selectedUser[field]);
      await api.patch(
        `/user/admin/users/${selectedUser.id}/`,
        Object.fromEntries(changedFields.map((field) => [field, editDraft[field]])),
      );
      setSuccess(t('adminUsers.messages.userUpdated'));
      setEditDialogOpen(false);
      loadUsers();
      setTimeout(() => setSuccess(''), 3000);
    } catch (err: any) {
      setError(err.response?.data?.detail || t('adminUsers.errors.updateUserFailed'));
    }
  };

  const handleToggleActive = async (user: User) => {
    try {
      await api.post(`/user/admin/users/${user.id}/toggle_active/`);
      setSuccess(t(user.is_active ? 'adminUsers.messages.userDeactivated' : 'adminUsers.messages.userActivated'));
      loadUsers();
      setTimeout(() => setSuccess(''), 3000);
    } catch (err: any) {
      setError(err.response?.data?.detail || t('adminUsers.errors.toggleStatusFailed'));
    }
  };

  const handleRecalculateStorage = async (user: User) => {
    try {
      await api.post(`/user/admin/users/${user.id}/reset_storage/`);
      setSuccess(t('adminUsers.messages.storageRecalculated'));
      loadUsers();
      loadSystemStats();
      setTimeout(() => setSuccess(''), 3000);
    } catch (err: any) {
      setError(err.response?.data?.detail || t('adminUsers.errors.recalculateStorageFailed'));
    }
  };

  const handleReset2FA = async () => {
    if (!selectedUser || resetStatus !== 'confirming') return;
    setResetStatus('pending');
    try {
      await api.post(`/user/admin/users/${selectedUser.id}/reset_2fa/`);
      setResetStatus('success');
      loadUsers();
    } catch {
      setResetStatus('error');
    }
  };

  const openDeleteConfirm = (user: User) => {
    setSelectedUser(user);
    setDeleteConfirmText('');
    setDeleteConfirmOpen(true);
  };

  const handleDeleteUser = async () => {
    if (!selectedUser || deleteConfirmText !== selectedUser.username) return;
    try {
      const response = await api.delete(`/user/admin/users/${selectedUser.id}/delete_user/`);
      if (response.data.outcome === 'cleanup_incomplete' || response.data.file_errors?.length) {
        setSuccess('');
        setCleanupIncomplete(true);
      } else {
        setSuccess(t('adminUsers.messages.userDeleted'));
        setTimeout(() => setSuccess(''), 5000);
      }
      setDeleteConfirmOpen(false);
      setSelectedUser(null);
      loadUsers();
      loadSystemStats();
    } catch (err: any) {
      setError(err.response?.data?.detail || t('adminUsers.errors.deleteUserFailed'));
    }
  };

  const openEditDialog = (user: User) => {
    setSelectedUser(user);
    setResetStatus('idle');
    setEditDraft({
      is_admin: user.is_admin,
      is_active: user.is_active,
      storage_quota_gb: user.storage_quota_gb,
      max_channels: user.max_channels,
      max_playlists: user.max_playlists,
      user_notes: user.user_notes,
    });
    setEditDialogOpen(true);
  };

  const openUserDetails = (user: User) => {
    setSelectedUser(user);
    setUserDetailsOpen(true);
  };

  const getStorageColor = (percent: number) => {
    if (percent > 90) return 'error';
    if (percent > 75) return 'warning';
    return 'success';
  };

  return (
    <Box>
      <Box display="flex" justifyContent="space-between" alignItems="center" mb={3}>
        <Typography variant="h4" fontWeight="bold">
          {t('adminUsers.title')}
        </Typography>
        <Box>
          <IconButton aria-label={t('common.refresh')} onClick={() => loadUsers()} sx={{ mr: 1 }}>
            <RefreshIcon />
          </IconButton>
          <Button
            variant="contained"
            startIcon={<PersonAddIcon />}
            onClick={() => setCreateDraft({ ...NEW_USER })}
          >
            {t('adminUsers.actions.createUser')}
          </Button>
        </Box>
      </Box>

      {error && (
        <Alert severity="error" sx={{ mb: 2 }} onClose={() => setError('')}>
          {error}
        </Alert>
      )}

      {cleanupIncomplete && (
        <Alert severity="warning" sx={{ mb: 2 }} onClose={() => setCleanupIncomplete(false)}>
          {t('adminUsers.messages.cleanupIncomplete')}
        </Alert>
      )}

      {success && (
        <Alert severity="success" sx={{ mb: 2 }} onClose={() => setSuccess('')}>
          {success}
        </Alert>
      )}

      {/* System Statistics */}
      {systemStats && (
        <Grid container spacing={3} sx={{ mb: 3 }}>
          <Grid item xs={12} md={3}>
            <Card>
              <CardContent>
                <Box display="flex" alignItems="center" mb={1}>
                  <GroupIcon color="primary" sx={{ mr: 1 }} />
                  <Typography variant="h6">{t('adminUsers.stats.users')}</Typography>
                </Box>
                <Typography variant="h4">{systemStats.users.total}</Typography>
                <Typography variant="body2" color="text.secondary">
                  {t('adminUsers.stats.usersSummary', { active: systemStats.users.active, admins: systemStats.users.admin })}
                </Typography>
              </CardContent>
            </Card>
          </Grid>
          <Grid item xs={12} md={3}>
            <Card>
              <CardContent>
                <Box display="flex" alignItems="center" mb={1}>
                  <VideoLibraryIcon color="primary" sx={{ mr: 1 }} />
                  <Typography variant="h6">{t('adminUsers.stats.content')}</Typography>
                </Box>
                <Typography variant="h4">{systemStats.content.channels}</Typography>
                <Typography variant="body2" color="text.secondary">
                  {t('adminUsers.stats.contentSummary', { playlists: systemStats.content.playlists, audio: systemStats.content.audio_files })}
                </Typography>
              </CardContent>
            </Card>
          </Grid>
          <Grid item xs={12} md={3}>
            <Card>
              <CardContent>
                <Box display="flex" alignItems="center" mb={1}>
                  <StorageIcon color="primary" sx={{ mr: 1 }} />
                  <Typography variant="h6">{t('adminUsers.stats.storage')}</Typography>
                </Box>
                <Typography variant="h4">{systemStats.storage.used_gb.toFixed(1)} GB</Typography>
                <Typography variant="body2" color="text.secondary">
                  {t('adminUsers.stats.storageAllocated', { quota: systemStats.storage.quota_gb })}
                </Typography>
              </CardContent>
            </Card>
          </Grid>
        </Grid>
      )}

      {/* Users Table */}
      <TableContainer component={Paper}>
        <Table>
          <TableHead>
            <TableRow>
              <TableCell>{t('adminUsers.table.username')}</TableCell>
              <TableCell>{t('adminUsers.table.email')}</TableCell>
              <TableCell>{t('adminUsers.table.status')}</TableCell>
              <TableCell>{t('adminUsers.table.storage')}</TableCell>
              <TableCell>{t('adminUsers.table.content')}</TableCell>
              <TableCell>{t('adminUsers.table.joined')}</TableCell>
              <TableCell>{t('adminUsers.table.actions')}</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {loading ? (
              <TableRow>
                <TableCell colSpan={7} align="center">
                  <LinearProgress />
                </TableCell>
              </TableRow>
            ) : users.length === 0 ? (
              <TableRow>
                <TableCell colSpan={7} align="center">
                  {t('adminUsers.empty.noUsers')}
                </TableCell>
              </TableRow>
            ) : (
              users.map((user) => (
                <TableRow key={user.id}>
                  <TableCell>
                    <Box display="flex" alignItems="center">
                      {user.username}
                      {user.is_admin && (
                        <Chip label={t('adminUsers.role.admin')} size="small" color="primary" sx={{ ml: 1 }} />
                      )}
                    </Box>
                  </TableCell>
                  <TableCell>{user.email}</TableCell>
                  <TableCell>
                    <Chip
                      label={user.is_active ? t('adminUsers.status.active') : t('adminUsers.status.inactive')}
                      color={user.is_active ? 'success' : 'default'}
                      size="small"
                      icon={user.is_active ? <CheckCircleIcon /> : <BlockIcon />}
                    />
                  </TableCell>
                  <TableCell>
                    <Box width={120}>
                      <Typography variant="caption">
                        {user.storage_used_gb.toFixed(1)} / {user.storage_quota_gb} GB
                      </Typography>
                      <LinearProgress
                        variant="determinate"
                        value={Math.min(user.storage_percent_used, 100)}
                        color={getStorageColor(user.storage_percent_used)}
                      />
                    </Box>
                  </TableCell>
                  <TableCell>
                    <Typography variant="body2">
                      {t('adminUsers.content.channelsCount', { count: user.stats.total_channels })}
                    </Typography>
                    <Typography variant="caption" color="text.secondary">
                      {t('adminUsers.content.summary', { playlists: user.stats.total_playlists, audio: user.stats.total_audio_files })}
                    </Typography>
                  </TableCell>
                  <TableCell>
                    <Typography variant="body2">
                      {formatDate(user.date_joined)}
                    </Typography>
                  </TableCell>
                  <TableCell>
                    <Tooltip title={t('adminUsers.actions.userDetails')}>
                      <IconButton size="small" onClick={() => openUserDetails(user)}>
                        <InfoIcon />
                      </IconButton>
                    </Tooltip>
                    <Tooltip title={t('adminUsers.actions.editUser')}>
                      <IconButton size="small" onClick={() => openEditDialog(user)}>
                        <EditIcon />
                      </IconButton>
                    </Tooltip>
                    <Tooltip title={user.is_active ? t('adminUsers.actions.deactivate') : t('adminUsers.actions.activate')}>
                      <IconButton size="small" onClick={() => handleToggleActive(user)}>
                        {user.is_active ? <BlockIcon /> : <CheckCircleIcon />}
                      </IconButton>
                    </Tooltip>
                    <Tooltip title={t('adminUsers.actions.deleteUser')}>
                      <IconButton size="small" color="error" onClick={() => openDeleteConfirm(user)}>
                        <DeleteIcon />
                      </IconButton>
                    </Tooltip>
                  </TableCell>
                </TableRow>
              ))
            )}
          </TableBody>
        </Table>
      </TableContainer>

      {(hasPreviousPage || hasNextPage) && (
        <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 1, mt: 1 }}>
          <Typography variant="body2" color="text.secondary">
            {t('adminUsers.pagination.position', { page, total: totalUsers })}
          </Typography>
          <IconButton
            aria-label={t('adminUsers.pagination.previous')}
            disabled={!hasPreviousPage || loading}
            onClick={() => loadUsers(page - 1)}
          >
            <PreviousPageIcon />
          </IconButton>
          <IconButton
            aria-label={t('adminUsers.pagination.next')}
            disabled={!hasNextPage || loading}
            onClick={() => loadUsers(page + 1)}
          >
            <NextPageIcon />
          </IconButton>
        </Box>
      )}

      {/* Create User Dialog */}
      <Dialog open={createDraft !== null} onClose={() => setCreateDraft(null)} maxWidth="sm" fullWidth>
        <DialogTitle>{t('adminUsers.dialogs.create.title')}</DialogTitle>
        <DialogContent>
          <Box sx={{ pt: 2, display: 'flex', flexDirection: 'column', gap: 2 }}>
            <TextField
              label={t('adminUsers.fields.username')}
              value={createForm.username}
              onChange={(e) => setCreateDraft({ ...createForm, username: e.target.value })}
              fullWidth
              required
            />
            <TextField
              label={t('adminUsers.fields.email')}
              type="email"
              value={createForm.email}
              onChange={(e) => setCreateDraft({ ...createForm, email: e.target.value })}
              fullWidth
              required
            />
            <TextField
              label={t('adminUsers.fields.password')}
              type="password"
              value={createForm.password}
              onChange={(e) => setCreateDraft({ ...createForm, password: e.target.value })}
              fullWidth
              required
            />
            <TextField
              label={t('adminUsers.fields.confirmPassword')}
              type="password"
              value={createForm.password_confirm}
              onChange={(e) => setCreateDraft({ ...createForm, password_confirm: e.target.value })}
              fullWidth
              required
            />
            <TextField
              label={t('adminUsers.fields.storageQuotaGb')}
              type="number"
              value={createForm.storage_quota_gb}
              onChange={(e) => setCreateDraft({ ...createForm, storage_quota_gb: parseInt(e.target.value) })}
              fullWidth
            />
            <TextField
              label={t('adminUsers.fields.maxChannels')}
              type="number"
              value={createForm.max_channels}
              onChange={(e) => setCreateDraft({ ...createForm, max_channels: parseInt(e.target.value) })}
              fullWidth
            />
            <TextField
              label={t('adminUsers.fields.maxPlaylists')}
              type="number"
              value={createForm.max_playlists}
              onChange={(e) => setCreateDraft({ ...createForm, max_playlists: parseInt(e.target.value) })}
              fullWidth
            />
            <TextField
              label={t('adminUsers.fields.notes')}
              multiline
              rows={3}
              value={createForm.user_notes}
              onChange={(e) => setCreateDraft({ ...createForm, user_notes: e.target.value })}
              fullWidth
            />
            <FormControlLabel
              control={
                <Switch
                  checked={createForm.is_admin}
                  onChange={(e) => setCreateDraft({ ...createForm, is_admin: e.target.checked })}
                />
              }
              label={t('adminUsers.fields.adminUser')}
            />
            <FormControlLabel
              control={
                <Switch
                  checked={createForm.is_active}
                  onChange={(e) => setCreateDraft({ ...createForm, is_active: e.target.checked })}
                />
              }
              label={t('adminUsers.fields.active')}
            />
          </Box>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setCreateDraft(null)}>{t('common.cancel')}</Button>
          <Button onClick={handleCreateUser} variant="contained">
            {t('adminUsers.actions.createUser')}
          </Button>
        </DialogActions>
      </Dialog>

      {/* Edit User Dialog */}
      <Dialog open={editDialogOpen} onClose={() => setEditDialogOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle>{t('adminUsers.dialogs.edit.title', { username: selectedUser?.username || '' })}</DialogTitle>
        <DialogContent>
          <Box sx={{ pt: 2, display: 'flex', flexDirection: 'column', gap: 2 }}>
            <TextField
              label={t('adminUsers.fields.storageQuotaGb')}
              type="number"
              value={editDraft.storage_quota_gb}
              onChange={(e) => setEditDraft({ ...editDraft, storage_quota_gb: parseInt(e.target.value) })}
              fullWidth
            />
            <TextField
              label={t('adminUsers.fields.maxChannels')}
              type="number"
              value={editDraft.max_channels}
              onChange={(e) => setEditDraft({ ...editDraft, max_channels: parseInt(e.target.value) })}
              fullWidth
            />
            <TextField
              label={t('adminUsers.fields.maxPlaylists')}
              type="number"
              value={editDraft.max_playlists}
              onChange={(e) => setEditDraft({ ...editDraft, max_playlists: parseInt(e.target.value) })}
              fullWidth
            />
            <TextField
              label={t('adminUsers.fields.notes')}
              multiline
              rows={3}
              value={editDraft.user_notes}
              onChange={(e) => setEditDraft({ ...editDraft, user_notes: e.target.value })}
              fullWidth
            />
            <FormControlLabel
              control={
                <Switch
                  checked={editDraft.is_admin}
                  onChange={(e) => setEditDraft({ ...editDraft, is_admin: e.target.checked })}
                />
              }
              label={t('adminUsers.fields.adminUser')}
            />
            <FormControlLabel
              control={
                <Switch
                  checked={editDraft.is_active}
                  onChange={(e) => setEditDraft({ ...editDraft, is_active: e.target.checked })}
                />
              }
              label={t('adminUsers.fields.active')}
            />
            {selectedUser && (
              <Box display="flex" gap={1}>
                <Button
                  variant="outlined"
                  color="warning"
                  onClick={() => handleRecalculateStorage(selectedUser)}
                  fullWidth
                >
                  {t('adminUsers.actions.recalculateStorage')}
                </Button>
                <Button
                  variant="outlined"
                  color="warning"
                  onClick={() => setResetStatus('confirming')}
                  fullWidth
                >
                  {t('adminUsers.actions.reset2fa')}
                </Button>
              </Box>
            )}
          </Box>
        </DialogContent>
        {selectedUser && (resetStatus === 'success' || resetStatus === 'error') && (
          <Alert severity={resetStatus} sx={{ mx: 3, overflowWrap: 'anywhere' }}>
            {t(resetStatus === 'success' ? 'adminUsers.messages.twoFaReset' : 'adminUsers.errors.resetTwoFaFailed', {
              username: selectedUser.username,
            })}
          </Alert>
        )}
        <DialogActions>
          <Button onClick={() => setEditDialogOpen(false)}>{t('common.cancel')}</Button>
          <Button onClick={handleUpdateUser} variant="contained">
            {t('adminUsers.actions.saveChanges')}
          </Button>
        </DialogActions>
      </Dialog>

      {selectedUser && (
        <ConfirmDialog
          open={resetStatus === 'confirming' || resetStatus === 'pending'}
          title={t('adminUsers.dialogs.reset2fa.title', { username: selectedUser.username })}
          message={t('adminUsers.dialogs.reset2fa.message')}
          confirmLabel={t('adminUsers.actions.reset2fa')}
          busy={resetStatus === 'pending'}
          onConfirm={handleReset2FA}
          onCancel={() => {
            if (resetStatus !== 'pending') setResetStatus('idle');
          }}
        />
      )}

      {/* User Details Dialog */}
      <Dialog open={userDetailsOpen} onClose={() => setUserDetailsOpen(false)} maxWidth="md" fullWidth>
        <DialogTitle>{t('adminUsers.dialogs.details.title', { username: selectedUser?.username || '' })}</DialogTitle>
        <DialogContent>
          {selectedUser && (
            <Box sx={{ pt: 2 }}>
              <Grid container spacing={2}>
                <Grid item xs={6}>
                  <Typography variant="subtitle2" color="text.secondary">
                    {t('adminUsers.fields.email')}
                  </Typography>
                  <Typography variant="body1">{selectedUser.email}</Typography>
                </Grid>
                <Grid item xs={6}>
                  <Typography variant="subtitle2" color="text.secondary">
                    {t('adminUsers.fields.status')}
                  </Typography>
                  <Chip
                    label={selectedUser.is_active ? t('adminUsers.status.active') : t('adminUsers.status.inactive')}
                    color={selectedUser.is_active ? 'success' : 'default'}
                    size="small"
                  />
                </Grid>
                <Grid item xs={6}>
                  <Typography variant="subtitle2" color="text.secondary">
                    {t('adminUsers.fields.role')}
                  </Typography>
                  <Chip
                    label={selectedUser.is_admin ? t('adminUsers.role.admin') : t('adminUsers.role.user')}
                    color={selectedUser.is_admin ? 'primary' : 'default'}
                    size="small"
                  />
                </Grid>
                <Grid item xs={6}>
                  <Typography variant="subtitle2" color="text.secondary">
                    {t('adminUsers.fields.storageUsage')}
                  </Typography>
                  <Typography variant="body1">
                    {selectedUser.storage_used_gb.toFixed(2)} / {selectedUser.storage_quota_gb} GB
                    ({selectedUser.storage_percent_used.toFixed(1)}%)
                  </Typography>
                </Grid>
                <Grid item xs={6}>
                  <Typography variant="subtitle2" color="text.secondary">
                    {t('adminUsers.fields.channels')}
                  </Typography>
                  <Typography variant="body1">
                    {selectedUser.stats.total_channels} / {selectedUser.max_channels}
                  </Typography>
                </Grid>
                <Grid item xs={6}>
                  <Typography variant="subtitle2" color="text.secondary">
                    {t('adminUsers.fields.playlists')}
                  </Typography>
                  <Typography variant="body1">
                    {selectedUser.stats.total_playlists} / {selectedUser.max_playlists}
                  </Typography>
                </Grid>
                <Grid item xs={6}>
                  <Typography variant="subtitle2" color="text.secondary">
                    {t('adminUsers.fields.audioFiles')}
                  </Typography>
                  <Typography variant="body1">{selectedUser.stats.total_audio_files}</Typography>
                </Grid>
                <Grid item xs={6}>
                  <Typography variant="subtitle2" color="text.secondary">
                    {t('adminUsers.fields.dateJoined')}
                  </Typography>
                  <Typography variant="body1">
                    {formatDateTime(selectedUser.date_joined)}
                  </Typography>
                </Grid>
                <Grid item xs={6}>
                  <Typography variant="subtitle2" color="text.secondary">
                    {t('adminUsers.fields.lastLogin')}
                  </Typography>
                  <Typography variant="body1">
                    {selectedUser.last_login
                      ? formatDateTime(selectedUser.last_login)
                      : t('adminUsers.values.never')}
                  </Typography>
                </Grid>
              </Grid>
            </Box>
          )}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setUserDetailsOpen(false)}>{t('common.close')}</Button>
        </DialogActions>
      </Dialog>

      {/* Delete User Confirmation Dialog */}
      <Dialog open={deleteConfirmOpen} onClose={() => setDeleteConfirmOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle sx={{ display: 'flex', alignItems: 'center', gap: 1, color: 'error.main' }}>
          <WarningIcon /> {t('adminUsers.dialogs.delete.title')}
        </DialogTitle>
        <DialogContent>
          <Alert severity="error" sx={{ mb: 2 }}>
            {t('adminUsers.dialogs.delete.warning')}
          </Alert>
          <Typography variant="body2" sx={{ mb: 1 }}>
            {t('adminUsers.dialogs.delete.bullets.audio')}<br />
            {t('adminUsers.dialogs.delete.bullets.playlists')}<br />
            {t('adminUsers.dialogs.delete.bullets.channels')}<br />
            {t('adminUsers.dialogs.delete.bullets.downloads')}<br />
            {t('adminUsers.dialogs.delete.bullets.history')}<br />
            {t('adminUsers.dialogs.delete.bullets.account')}
          </Typography>
          <Typography variant="body1" sx={{ mt: 2, mb: 1 }}>
            {t('adminUsers.dialogs.delete.confirmPrompt', { username: selectedUser?.username || '' })}
          </Typography>
          <TextField
            fullWidth
            placeholder={selectedUser?.username}
            value={deleteConfirmText}
            onChange={(e) => setDeleteConfirmText(e.target.value)}
            autoFocus
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setDeleteConfirmOpen(false)}>{t('common.cancel')}</Button>
          <Button
            onClick={handleDeleteUser}
            variant="contained"
            color="error"
            disabled={deleteConfirmText !== selectedUser?.username}
          >
            {t('adminUsers.actions.deletePermanently')}
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
};

export default AdminUsersPage;
