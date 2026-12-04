# Load a small P/Invoke helper type, compiled once and cached.
# Since the restart of 2026-12-04, Add-Type's compile into %TEMP% fails intermittently with
# "Access to the path ...dll is denied" (a 0-byte DLL; about 2 in 3 tries under the bot's
# service), while loading an already compiled DLL always works. So: load the cached DLL;
# on a miss compile it to the cache, retrying; only then fall back to an in-memory compile.
# The cache name carries a hash of the source, a runtime identity: a changed source compiles anew.
function Import-FCNativeType {
 param([Parameter(Mandatory)][string]$Name,[Parameter(Mandatory)][string]$Source,[int]$Tries=10)
 if($Name -as [type]){return}
 $sha=[System.Security.Cryptography.SHA256]::Create()
 $id=-join ($sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($Source))[0..7]|ForEach-Object {$_.ToString('x2')})
 $dir=Join-Path $env:LOCALAPPDATA 'fc-hustle\native'
 $dll=Join-Path $dir "$Name-$id.dll"
 if(Test-Path $dll){
  try{Add-Type -Path $dll -ErrorAction Stop;if($Name -as [type]){return}}catch{}
 }
 New-Item -ItemType Directory -Force $dir|Out-Null
 for($i=0;$i -lt $Tries;$i++){
  $tmp=Join-Path $dir ("$Name-$id-"+[guid]::NewGuid().ToString('N')+'.dll')
  try{
   Add-Type -OutputAssembly $tmp -TypeDefinition $Source -ErrorAction Stop
   if((Test-Path $tmp) -and (Get-Item $tmp).Length -gt 0){
    if(!(Test-Path $dll)){Move-Item $tmp $dll -ErrorAction SilentlyContinue}
    $load=if(Test-Path $dll){$dll}else{$tmp}
    Add-Type -Path $load -ErrorAction Stop
    if($Name -as [type]){return}
   }
  }catch{Start-Sleep -Milliseconds 300}
  finally{if(Test-Path $tmp){Remove-Item -Force $tmp -ErrorAction SilentlyContinue}}
 }
 Add-Type -TypeDefinition $Source
}
