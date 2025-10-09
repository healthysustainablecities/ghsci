import { createRoot } from 'react-dom/client';
import App from './App.tsx';
import './index.css';
// Configure axios defaults directly
import axios from 'axios';


// Set the base URL for all axios requests
axios.defaults.baseURL = 'http://localhost:8000';
axios.defaults.timeout = 300000;

createRoot(document.getElementById('root')!).render(<App />);
