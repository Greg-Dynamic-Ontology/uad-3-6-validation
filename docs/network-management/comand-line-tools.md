Here are the common **Windows networking commands** you can run in your PyCharm
terminal or Command Prompt.

| Command | What it tells you | Example |
|---|---|---|
| `ipconfig` | Your computer’s local IP address and network gateway | `ipconfig` |
| `ipconfig /all` | Detailed network settings, including DNS servers | `ipconfig /all` |
| `ping` | Whether a computer responds and how long replies take | `ping privateemail.com` |
| `tracert` | The network route toward a destination | `tracert privateemail.com` |
| `pathping` | Route information plus packet-loss measurements; takes several minutes | `pathping privateemail.com` |
| `nslookup` | Looks up a domain’s IP address | `nslookup privateemail.com` |
| `nslookup -type=MX` | Shows which servers receive email for a domain | `nslookup -type=MX dynamicontology.com` |
| `netstat -ano` | Lists connections and listening ports, with process IDs | `netstat -ano` |
| `curl -I` | Checks a website’s HTTP response headers | `curl -I https://privateemail.com` |
| `arp -a` | Lists nearby network devices your computer has learned about | `arp -a` |
| `route print` | Shows how your computer chooses network routes | `route print` |

For **your UAD server on port 4000**:

```bat
netstat -ano | findstr :4000
curl -I http://localhost:4000/signed-out
```

To check whether a specific remote port accepts connections, run this from Command Prompt:

```bat
powershell -NoProfile -Command "Test-NetConnection mail.privateemail.com -Port 993"
```

Port **993** is used for secure mailbox reading through IMAP.

For the email problem, start with:

```bat
nslookup -type=MX dynamicontology.com
```

These commands can check connectivity and email routing. They cannot establish whether WorkOS sent a particular message or why it was delayed. Also, a failed `ping` or `*` in `tracert` can mean replies are blocked—not that the service is down.