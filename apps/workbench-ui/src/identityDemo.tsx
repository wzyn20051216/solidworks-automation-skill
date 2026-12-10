import { createRoot } from "react-dom/client";
import { CadPreview } from "./CadPreview";
import "./styles.css";

const root = createRoot(document.getElementById("root") as HTMLElement);
root.render(
  <div style={{ padding: 24, maxWidth: 1400, margin: "0 auto" }}>
    <CadPreview
      artifact={{
        path: "/identity-demo/demo-plate.glb",
        kind: "glb",
        exists: true,
        identityMapping: "/identity-demo/demo-plate.mapping.json",
        sourceArtifact: "demo/demo-plate.sldprt",
        sourceBackend: "sw_identity",
      }}
    />
  </div>,
);
