import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter, Routes, Route } from "react-router-dom";
import "./index.css";
import Layout from "./components/Layout";
import DashboardPage from "./pages/DashboardPage";
import TokenPage from "./pages/TokenPage";
import MethodologyPage from "./pages/MethodologyPage";
import CalibrationPage from "./pages/CalibrationPage";
import FokkerPlanckPage from "./pages/FokkerPlanckPage";
import FokkerPlanckV2Page from "./pages/FokkerPlanckV2Page";
import FpLivePage from "./pages/FpLivePage";
import NeuronPage from "./pages/NeuronPage";
import PumpRadarPage from "./pages/PumpRadarPage";
import ReviewPage from "./pages/ReviewPage";

const root = ReactDOM.createRoot(document.getElementById("root"));
root.render(
  <React.StrictMode>
    <BrowserRouter>
      <Routes>
        <Route element={<Layout />}>
          <Route path="/" element={<DashboardPage />} />
          <Route path="/pump-radar" element={<PumpRadarPage />} />
          <Route path="/review" element={<ReviewPage />} />
          <Route path="/review/:symbol" element={<ReviewPage />} />
          <Route path="/token/:symbol" element={<TokenPage />} />
          <Route path="/fokker-planck" element={<FokkerPlanckPage />} />
          <Route path="/fokker-planck/:symbol" element={<FokkerPlanckPage />} />
          <Route path="/fokker-planck-v2" element={<FokkerPlanckV2Page />} />
          <Route path="/fokker-planck-v2/:symbol" element={<FokkerPlanckV2Page />} />
          <Route path="/fp-live" element={<FpLivePage />} />
          <Route path="/fp-live/:symbol" element={<FpLivePage />} />
          <Route path="/neuron" element={<NeuronPage />} />
          <Route path="/methodology" element={<MethodologyPage />} />
          <Route path="/calibration" element={<CalibrationPage />} />
          <Route path="*" element={<DashboardPage />} />
        </Route>
      </Routes>
    </BrowserRouter>
  </React.StrictMode>
);
