import { createRoot } from "react-dom/client";
import { CadPreview } from "./CadPreview";
import "./styles.css";

const root = createRoot(document.getElementById("root") as HTMLElement);
root.render(
  <div style={{ padding: 24, maxWidth: 1400, margin: "0 auto" }}>
    <CadPreview
      artifact={{
        path: "/identity-demo/change-demo.glb",
        kind: "glb",
        exists: true,
        identityMapping: "/identity-demo/change-demo.mapping.json",
        changeImpact: "/identity-demo/change-demo.impact.json",
        sourceArtifact: "demo/change-demo.sldprt",
        sourceBackend: "sw_identity",
      }}
    />
  </div>,
);
