import React from 'react'
import ReactDOM from 'react-dom/client'
import { Navigate, BrowserRouter, Routes, Route } from 'react-router-dom'
import AppV2 from './AppV2.tsx'
import SessionList from './components/SessionList.tsx'
import './index.css'

const LegacyApp = React.lazy(() => import('./App.tsx'))

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<Navigate to="/v2" replace />} />
        <Route path="/legacy" element={<React.Suspense fallback={null}><LegacyApp /></React.Suspense>} />
        <Route path="/v2" element={<AppV2 />} />
        <Route path="/v2/list" element={<SessionList />} />
        <Route path="/v2/:id" element={<AppV2 />} />
      </Routes>
    </BrowserRouter>
  </React.StrictMode>,
)
