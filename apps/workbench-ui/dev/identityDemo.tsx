import { createRoot } from "react-dom/client";
import { CadPreview } from "../src/CadPreview";
import "../src/styles.css";

const root = createRoot(document.getElementById("root") as HTMLElement);
root.render(
  <div style={{ padding: 24, maxWidth: 1400, margin: "0 auto" }}>
    <CadPreview
      artifact={{
        path: "/dev/identity-demo/change-demo.glb",
        kind: "glb",
        exists: true,
        identityMapping: "/dev/identity-demo/change-demo.mapping.json",
        changeImpact: "/dev/identity-demo/change-demo.impact.json",
        sourceArtifact: "demo/change-demo.sldprt",
        sourceBackend: "sw_identity",
      }}
      onRegenerate={() => { (window as unknown as { __regenClicked: boolean }).__regenClicked = true; }}
    />
  </div>,
);
