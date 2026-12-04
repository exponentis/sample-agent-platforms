import { createRoot } from "react-dom/client";
import App from "./App.jsx";
import "./index.css";

// shadcn's theme is dark under `.dark`: the system's setting, followed as it changes (as the client's).
const dark = window.matchMedia("(prefers-color-scheme: dark)");
const themed = () => document.documentElement.classList.toggle("dark", dark.matches);
themed();
dark.addEventListener("change", themed);

createRoot(document.getElementById("root")).render(<App />);
