const form=document.getElementById("resultForm"), statusText=document.getElementById("status"), submitButton=document.getElementById("getResult");
const collegeSelect=document.getElementById("college");
const BEU_RESULT_URL="https://beu-bih.ac.in/result-one";
document.getElementById("openBeu").addEventListener("click",()=>{
  const reg=document.getElementById("registrationNumber").value.trim();
  if(!/^\\d{11}$/.test(reg)){
    statusText.textContent="Enter your 11-digit BEU registration number first.";
    document.getElementById("registrationNumber").focus();
    return;
  }
  // Open directly from the click handler so browser popup blockers do not block it.
  window.open(BEU_RESULT_URL,"_blank","noopener,noreferrer");
  statusText.textContent="BEU's official result page opened in a new tab. Enter the same registration number there, check your result and download its PDF.";
});
fetch("/api/config").then(r=>r.json()).then(c=>{(c.colleges||[]).forEach(name=>{const o=document.createElement("option");o.value=name;o.textContent=name;collegeSelect.appendChild(o);});}).catch(()=>{});
form.addEventListener("submit",async e=>{e.preventDefault();const reg=document.getElementById("registrationNumber").value.trim(),file=document.getElementById("resultPdf").files[0];if(!/^\\d{11}$/.test(reg)){statusText.textContent="Enter a valid 11-digit registration number.";return;}if(!file){statusText.textContent="Upload your BEU result PDF.";return;}if(!document.getElementById("studentConsent").checked){statusText.textContent="Consent is required.";return;}
const rows=document.getElementById("subjects").value.split(/\\r?\\n/).map(line=>line.split("|").map(x=>x.trim())).filter(x=>x.length>1).map(x=>({code:x[0],name:x[1],total:x[2],grade:x[3]}));if(rows.some(x=>!x.code||!x.name||!x.total||!x.grade)){statusText.textContent="Each subject line must contain code, name, total marks and grade separated by |.";return;}
const data=new FormData();data.append("registration_number",reg);data.append("college",collegeSelect.value);data.append("branch",document.getElementById("branch").value.trim());data.append("sgpa",document.getElementById("sgpa").value);data.append("subjects",JSON.stringify(rows));data.append("consent","yes");data.append("consent_version","1.0");data.append("result_pdf",file);
submitButton.disabled=true;statusText.textContent="Reading your result PDF…";document.getElementById("preview").hidden=true;
try{const r=await fetch("/api/student/preview",{method:"POST",body:data}),p=await r.json();if(!r.ok)throw new Error(p.detail||"Could not process the PDF.");const details=document.getElementById("previewDetails");details.replaceChildren();[["Student name",p.student_name||"Not detected — check PDF layout"],["Semester",p.semester||"Not detected — check PDF layout"],["Registration number",p.registration_number],["College",p.college],["Branch",p.branch],["SGPA",p.sgpa],["Subjects entered",String(p.subjects.length)]].forEach(([k,v])=>{const dt=document.createElement("dt"),dd=document.createElement("dd");dt.textContent=k;dd.textContent=v;details.append(dt,dd);});document.getElementById("preview").hidden=false;statusText.textContent=p.message+" "+p.extraction_note;}catch(err){statusText.textContent=err.message;}finally{submitButton.disabled=false;}});
