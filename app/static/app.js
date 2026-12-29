const fileInput = document.getElementById("csvFile");
const message = document.getElementById("message");
const result = document.getElementById("result");
const previewBtn = document.getElementById("previewBtn");
const exportBtn = document.getElementById("exportBtn");

function selectedFile() {
  const file = fileInput.files && fileInput.files[0];
  if (!file) { message.textContent = "Choose a CSV file first."; return null; }
  if (!file.name.toLowerCase().endsWith(".csv")) { message.textContent = "Please choose a .csv file."; return null; }
  return file;
}
async function sendFile(url, button, download) {
  const file = selectedFile();
  if (!file) return;
  const data = new FormData(); data.append("file", file);
  button.disabled = true; message.textContent = "Processing…";
  try {
    const response = await fetch(url, {method:"POST", body:data});
    if (!response.ok) {
      const error = await response.json().catch(()=>({detail:"Request failed"}));
      throw new Error(error.detail || "Request failed");
    }
    if (download) {
      const blob = await response.blob();
      const objectUrl = URL.createObjectURL(blob);
      const a = document.createElement("a"); a.href = objectUrl; a.download = "beu-registration-list.xlsx";
      document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(objectUrl);
      message.textContent = "Excel file prepared.";
    } else {
      const data = await response.json();
      result.hidden = false;
      result.textContent = "Valid unique registration numbers: " + data.valid_count +
        "\nInvalid-format rows: " + data.invalid_count +
        "\n\nFormat check only — no BEU student or result verification has been performed.";
      result.style.whiteSpace = "pre-wrap";
      message.textContent = "Validation complete.";
    }
  } catch (error) { message.textContent = error.message; }
  finally { button.disabled = false; }
}
previewBtn.addEventListener("click", () => sendFile("/api/results/preview", previewBtn, false));
exportBtn.addEventListener("click", () => sendFile("/api/results/export-csv", exportBtn, true));

const resultFile = document.getElementById("resultFile");
const adminToken = document.getElementById("adminToken");
const resultMessage = document.getElementById("resultMessage");
const resultSummary = document.getElementById("resultSummary");
async function resultAction(path, button, download) {
  const file = resultFile.files && resultFile.files[0];
  if (!file) { resultMessage.textContent = "Choose an authorized CSV or XLSX result file."; return; }
  const token = adminToken.value.trim();
  if (!token) { resultMessage.textContent = "Enter the admin token configured by the site administrator."; return; }
  const form = new FormData(); form.append("file", file);
  button.disabled = true; resultMessage.textContent = "Processing…";
  try {
    const response = await fetch(path, {method:"POST", headers:{"X-Admin-Token":token}, body:form});
    if (!response.ok) { const e=await response.json().catch(()=>({detail:"Request failed"})); throw new Error(e.detail || "Request failed"); }
    if (download) {
      const blob=await response.blob(), url=URL.createObjectURL(blob);
      const a=document.createElement("a"); a.href=url; a.download=path.endsWith(".pdf")?"beu-college-results.pdf":"beu-college-results.xlsx";
      document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(url);
      resultMessage.textContent="Report generated.";
    } else {
      const data=await response.json();
      resultSummary.hidden=false;
      resultSummary.textContent="Rows ready: "+data.row_count+"\nInvalid registration rows skipped: "+data.invalid_rows_skipped+"\n\n"+data.note;
      resultSummary.style.whiteSpace="pre-wrap";
      resultMessage.textContent="Preview validated.";
    }
  } catch(e) { resultMessage.textContent=e.message; }
  finally { button.disabled=false; }
}
document.getElementById("resultPreviewBtn").addEventListener("click", e=>resultAction("/api/results/result-preview",e.currentTarget,false));
document.getElementById("xlsxBtn").addEventListener("click", e=>resultAction("/api/results/export-results.xlsx",e.currentTarget,true));
document.getElementById("pdfBtn").addEventListener("click", e=>resultAction("/api/results/export-results.pdf",e.currentTarget,true));
