const form=document.getElementById("resultForm");
const statusText=document.getElementById("status");
const submitButton=document.getElementById("getResult");
const preview=document.getElementById("preview");
const registrationInput=document.getElementById("registrationNumber");
const pdfInput=document.getElementById("resultPdf");
const consentInput=document.getElementById("studentConsent");
let reviewGeneration=0;
function clearPreview(){
  reviewGeneration++;
  preview.hidden=true;
  document.getElementById("previewDetails").replaceChildren();
  preview.querySelectorAll(".extracted-subjects,#confirmResult").forEach(el=>el.remove());
}
registrationInput.addEventListener("input",clearPreview);
pdfInput.addEventListener("change",clearPreview);
consentInput.addEventListener("change",clearPreview);
const BEU_RESULT_URL="https://beu-bih.ac.in/result-one";
document.getElementById("openBeu").addEventListener("click",()=>{
  const reg=document.getElementById("registrationNumber").value.trim();
  if(!/^\d{11}$/.test(reg)){statusText.textContent="Enter your 11-digit BEU registration number first.";document.getElementById("registrationNumber").focus();return;}
  window.open(BEU_RESULT_URL,"_blank","noopener,noreferrer");
  statusText.textContent="Enter the same registration number on BEU's website, download the result PDF, then upload it here.";
});
form.addEventListener("submit",async e=>{
  e.preventDefault();
  const reg=document.getElementById("registrationNumber").value.trim();
  const file=document.getElementById("resultPdf").files[0];
  if(!/^\d{11}$/.test(reg)){statusText.textContent="Enter a valid 11-digit registration number.";return;}
  if(!file){statusText.textContent="Upload your BEU result PDF.";return;}
  if(!document.getElementById("studentConsent").checked){statusText.textContent="Consent is required.";return;}
  const data=new FormData();
  data.append("registration_number",reg);
  data.append("consent","yes");
  data.append("consent_version","1.0");
  data.append("result_pdf",file);
  submitButton.disabled=true;statusText.textContent="Extracting student details, subjects, marks and SGPA from your PDF…";
  clearPreview();
  const generation=reviewGeneration;
  try{
    const r=await fetch("/api/student/preview",{method:"POST",body:data});
    const p=await r.json();
    if(!r.ok)throw new Error(p.detail||"Could not process the PDF.");
    if(generation!==reviewGeneration)return;
    const details=document.getElementById("previewDetails");details.replaceChildren();
    [["Student name",p.student_name],["Registration number",p.registration_number],["College",p.college],["Branch",p.branch],["Semester",p.semester],["SGPA",p.sgpa||"Not found"],["Current CGPA",p.cgpa||"Not found"],["Result",p.result_status||"Not found"]].forEach(([k,v])=>{const dt=document.createElement("dt"),dd=document.createElement("dd");dt.textContent=k;dd.textContent=v??"";details.append(dt,dd);});
    const table=document.createElement("table");table.className="extracted-subjects";
    const headers=["Subject code","Subject name","ESE","IA","Total","Grade","Credit"];
    const thead=document.createElement("thead"),trh=document.createElement("tr");
    headers.forEach(h=>{const th=document.createElement("th");th.textContent=h;trh.append(th);});thead.append(trh);table.append(thead);
    const tbody=document.createElement("tbody");
    p.subjects.forEach(s=>{const tr=document.createElement("tr");[s.code,s.name,s.external_marks,s.internal_marks,s.total_marks,s.grade,s.credit].forEach(v=>{const td=document.createElement("td");td.textContent=v??"";tr.append(td);});tbody.append(tr);});
    table.append(tbody);details.after(table);
    document.getElementById("preview").hidden=false;

    let confirmButton=document.getElementById("confirmResult");
    if(!confirmButton){
      confirmButton=document.createElement("button");
      confirmButton.id="confirmResult";confirmButton.type="button";
      confirmButton.textContent="Confirm and securely save my result";
      document.getElementById("preview").append(confirmButton);
    }
    confirmButton.onclick=async()=>{
      if(generation!==reviewGeneration||registrationInput.value.trim()!==reg||pdfInput.files[0]!==file||!consentInput.checked){
        clearPreview();statusText.textContent="Your submission changed. Review the current PDF again before saving.";return;
      }
      registrationInput.disabled=pdfInput.disabled=consentInput.disabled=submitButton.disabled=true;
      confirmButton.disabled=true;statusText.textContent="Saving your confirmed result…";
      const saveData=new FormData();
      saveData.append("registration_number",reg);saveData.append("consent","yes");
      saveData.append("consent_version","1.0");saveData.append("result_pdf",file);
      try{
        const saved=await fetch("/api/student/confirm",{method:"POST",body:saveData});
        const body=await saved.json();
        if(!saved.ok)throw new Error(body.detail||"Could not save result.");
        statusText.textContent=body.message;
        confirmButton.textContent="Result saved";
      }catch(err){statusText.textContent=err.message;confirmButton.disabled=false;}
      finally{registrationInput.disabled=pdfInput.disabled=consentInput.disabled=submitButton.disabled=false;}
    };

    statusText.textContent=p.message+" "+p.extraction_note;
  }catch(err){if(generation===reviewGeneration)statusText.textContent=err.message;}
  finally{submitButton.disabled=false;}
});

