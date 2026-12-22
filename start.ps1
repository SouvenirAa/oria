param([switch]$Stop, [switch]$Full, [string]$Repository, [string]$DatasetDir)
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot -StackName OriaDemo
$previous = @($env:ORIA_DATASET_REPO, $env:ORIA_DATASET_DIR, $env:ORIA_DATASET_LOCAL)
try {
    if (($Repository -or $DatasetDir) -and -not $Full) { throw 'Use -Full to select a dataset.' }
    if ($Repository -and $DatasetDir) { throw 'Choose either -Repository or -DatasetDir.' }
    $mode = if ($Full) { 'full' } else { 'demo' }
    $config = "deploy/.env.$mode"
    if (-not (Test-Path -LiteralPath $config)) {
        if ($Stop) { throw "No local $mode configuration found." }
        function New-OriaDemoSecret {
            $bytes = [byte[]]::new(32)
            $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
            try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
            [Convert]::ToBase64String($bytes).Replace('+','-').Replace('/','_')
        }
        $content = @(
            'ORIA_DEMO_DEEPSEEK_KEY='
            "ORIA_DEMO_DB_PASSWORD=$((New-OriaDemoSecret).TrimEnd('='))"
            "ORIA_DEMO_ACCESS_TOKEN=$((New-OriaDemoSecret).TrimEnd('='))"
            "ORIA_DEMO_ENCRYPTION_KEY=$(New-OriaDemoSecret)"
        )
        if ($Full) {
            $content += @('ORIA_FULL_RETRIEVAL_CALLS=0','ORIA_FULL_EMBEDDING_KEY=','ORIA_FULL_RERANK_KEY=')
        }
        $content = $content -join "`n"
        $file = [IO.File]::Open((Join-Path $PSScriptRoot $config), 'CreateNew', 'Write')
        try {
            $bytes = [Text.Encoding]::ASCII.GetBytes($content + "`n")
            $file.Write($bytes, 0, $bytes.Length)
        } finally { $file.Dispose() }
    }
    $compose = @('compose','-p',"oria-$mode",'--env-file',$config,'-f','compose.yaml','-f','compose.demo.yaml')
    if ($Full) {
        $compose += @('-f','compose.full.yaml')
        if ($DatasetDir) {
            if (-not (Test-Path -LiteralPath $DatasetDir -PathType Container)) { throw 'Dataset folder not found.' }
            $env:ORIA_DATASET_DIR = (Resolve-Path -LiteralPath $DatasetDir).Path
            $env:ORIA_DATASET_LOCAL = '1'
        } elseif (-not $Stop) {
            if (-not $Repository -and (Get-Command git -ErrorAction SilentlyContinue)) {
                $origin = git config --get remote.origin.url
                if ($origin -cmatch '^(https://github\.com/|git@github\.com:|ssh://git@github\.com/)([a-zA-Z0-9_-]+/[a-zA-Z0-9._-]+)/?$') {
                    $Repository = $Matches[2] -replace '\.git$',''
                }
            }
            if ($Repository -and $Repository -notmatch '^[a-zA-Z0-9_-]+/[a-zA-Z0-9._-]+$') { throw 'Use -Repository owner/repo.' }
            $env:ORIA_DATASET_REPO = $Repository
        }
        if (-not $Stop) { Write-Output 'First full import may take several minutes. Watch: docker logs -f oria-full-init-1' }
    }
    if ($Stop) { & docker @compose stop }
    else { & docker @compose up --build -d --wait }
    if ($LASTEXITCODE -ne 0) { throw "Oria $mode failed. Check docker logs oria-$mode-init-1 and see README.md." }
    if (-not $Stop) {
        $endpoint = & docker @compose port frontend 80
        if ($LASTEXITCODE -ne 0) { throw 'Cannot determine the Oria frontend address.' }
        Write-Output "Oria is ready at http://$endpoint/"
        Write-Output "Use Model Management in the app or fill ORIA_DEMO_DEEPSEEK_KEY in $config and start again."
    }
} finally {
    $env:ORIA_DATASET_REPO, $env:ORIA_DATASET_DIR, $env:ORIA_DATASET_LOCAL = $previous
    Pop-Location -StackName OriaDemo
}
