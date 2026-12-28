import axios from 'axios';
import { API_BASE_URL } from '../utils/constants';
import { attachParsedApiError } from './error';

const apiClient = axios.create({
  baseURL: API_BASE_URL,
  timeout: 30000,
  withCredentials: true,
  headers: {
    'Content-Type': 'application/json',
  },
});

apiClient.interceptors.response.use(
  (response) => response,
  (error) => {
    const status = error.response?.status;
    const errorCode = error.response?.data?.error;
    const path = window.location.pathname + window.location.search + window.location.hash;
    if (status === 401 && !path.startsWith('/login')) {
      const redirect = encodeURIComponent(path);
      window.location.assign(`/login?redirect=${redirect}`);
    } else if (
      status === 403 &&
      (errorCode === 'pending_approval' || errorCode === 'account_disabled') &&
      !path.startsWith('/login')
    ) {
      window.location.assign('/login');
    }
    attachParsedApiError(error);
    return Promise.reject(error);
  }
);

export default apiClient;
