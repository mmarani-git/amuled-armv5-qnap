// Starts a headless browser for scripts/webui-e2e.mjs and returns a puppeteer-core Browser.
//
// kind "windows": a Windows Chrome/Edge started from WSL. Its DevTools port listens on the Windows
// loopback only and the Windows firewall hides it from WSL, so the connection goes through a
// stdio bridge: for every DevTools connection, powershell.exe runs a tiny TCP relay whose
// stdin/stdout are piped to a loopback server here. No firewall rule and no outside network.
// kind "linux": puppeteer launches a Linux executable normally.
import { spawn, spawnSync } from 'node:child_process';
import net from 'node:net';

const BRIDGE = `
Add-Type -TypeDefinition @"
using System; using System.IO; using System.Net.Sockets; using System.Threading;
public static class Bridge {
  public static void Run(int port) {
    var client = new TcpClient("127.0.0.1", port);
    var net = client.GetStream();
    var input = Console.OpenStandardInput();
    var output = Console.OpenStandardOutput();
    var up = new Thread(() => {
      var buf = new byte[65536]; int n;
      try { while ((n = input.Read(buf, 0, buf.Length)) > 0) { net.Write(buf, 0, n); net.Flush(); } } catch {}
      try { client.Close(); } catch {}
    });
    up.IsBackground = true; up.Start();
    var buf2 = new byte[65536]; int m;
    try { while ((m = net.Read(buf2, 0, buf2.Length)) > 0) { output.Write(buf2, 0, m); output.Flush(); } } catch {}
  }
}
"@
[Bridge]::Run(__PORT__)
`;

function encode(script) {
	return Buffer.from(script, 'utf16le').toString('base64');
}

export async function launchBrowser(puppeteer, { executable, kind, args = [] }) {
	if (kind === 'linux') {
		const browser = await puppeteer.launch({ executablePath: executable, headless: true, args: ['--no-sandbox', ...args] });
		return { browser, close: () => browser.close() };
	}
	const temp = spawnSync('cmd.exe', ['/c', 'echo %TEMP%'], { encoding: 'utf8' }).stdout.trim();
	const profile = `${temp}\\amule-webui-e2e-${process.pid}`;
	const child = spawn(executable, [
		'--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check', `--user-data-dir=${profile}`,
		'--remote-debugging-port=0', '--no-sandbox', ...args, 'about:blank',
	], { stdio: ['ignore', 'ignore', 'pipe'] });
	const endpoint = await new Promise((resolve, reject) => {
		let text = '';
		const timer = setTimeout(() => reject(new Error(`no DevTools endpoint: ${text}`)), 30000);
		child.stderr.on('data', (chunk) => {
			text += chunk;
			const match = /ws:\/\/127\.0\.0\.1:(\d+)(\/devtools\/browser\/[\w-]+)/.exec(text);
			if (match) {
				clearTimeout(timer);
				resolve({ port: Number(match[1]), path: match[2] });
			}
		});
		child.on('exit', () => reject(new Error(`browser exited: ${text}`)));
	});
	const bridges = new Set();
	const server = net.createServer((socket) => {
		const script = encode(BRIDGE.replace('__PORT__', String(endpoint.port)));
		const proc = spawn('powershell.exe', ['-NoProfile', '-NonInteractive', '-EncodedCommand', script], { stdio: ['pipe', 'pipe', 'ignore'] });
		bridges.add(proc);
		socket.pipe(proc.stdin);
		proc.stdout.pipe(socket);
		const end = () => {
			socket.destroy();
			proc.kill();
			bridges.delete(proc);
		};
		socket.on('close', end);
		socket.on('error', end);
		proc.on('exit', end);
		proc.stdin.on('error', () => {});
	});
	await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
	const local = server.address().port;
	const browser = await puppeteer.connect({ browserWSEndpoint: `ws://127.0.0.1:${local}${endpoint.path}`, protocolTimeout: 60000 });
	return {
		browser,
		async close() {
			try {
				await browser.close();
			} catch (error) {
				// already gone
			}
			for (const proc of bridges) {
				proc.kill();
			}
			server.close();
			child.kill();
			// Leave nothing of our own behind: only processes started with this profile.
			spawnSync('powershell.exe', ['-NoProfile', '-Command',
				`Get-CimInstance Win32_Process -Filter "Name='chrome.exe' or Name='msedge.exe'" | Where-Object { $_.CommandLine -like '*${profile.split('\\').pop()}*' -and $_.CommandLine -notlike '*--type=*' } | ForEach-Object { taskkill /PID $_.ProcessId /T /F | Out-Null }; Start-Sleep 1; Remove-Item -Recurse -Force '${profile}' -ErrorAction SilentlyContinue`]);
		},
	};
}
