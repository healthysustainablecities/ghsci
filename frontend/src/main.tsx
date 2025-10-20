import axios from 'axios';
import { createRoot } from 'react-dom/client';
import App from './App.tsx';
import { environment } from './config/environment';
import { API_CONFIG } from './constants/app';
import './index.css';

// Configure axios defaults using environment configuration
axios.defaults.baseURL = environment.API_BASE_URL;
axios.defaults.timeout = API_CONFIG.TIMEOUT;

createRoot(document.getElementById('root')!).render(<App />);
