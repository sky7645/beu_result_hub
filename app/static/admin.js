const token=document.getElementById("adminToken"),status=document.getElementById("adminStatus");
async function download(format){
 const key=token.value.trim();if(!key){status.textContent="Enter the administrator access key.";token.focus();return;}
 const params=new URLSearchParams();
 const college=document.getElementById("college").value.trim(),branch=document.getElementById("branch").value.trim(),semester=document.getElementById("semester").value;
 if(college)params.set("college",college);if(branch)params.set("branch",branch);if(semester)params.set("semester",semester);
 const url="/api/admin/results."+format+(params.toString()?"?"+params.toString():"");
 const button=document.getElementById(format);button.disabled=true;status.textContent="Preparing report from saved student records…";
 try{
  const response=await fetch(url,{headers:{"X-Admin-Token":key}});
  if(!response.ok){let message="Could not generate report.";try{const data=await response.json();message=data.detail||message;}catch{}throw new Error(message);}
  const blob=await response.blob(),objectUrl=URL.createObjectURL(blob),a=document.createElement("a");
  a.href=objectUrl;a.download=format==="pdf"?"beu-all-students-results.pdf":"beu-all-students-results.xlsx";document.body.append(a);a.click();a.remove();URL.revokeObjectURL(objectUrl);
  status.textContent="Report generated. Check your downloads.";
 }catch(error){status.textContent=error.message;}
 finally{button.disabled=false;}
}
document.getElementById("pdf").addEventListener("click",()=>download("pdf"));
document.getElementById("xlsx").addEventListener("click",()=>download("xlsx"));