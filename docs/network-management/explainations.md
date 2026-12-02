## 1 
Sent:     ```netstat -ano | findstr :4000 ```

Received:
TCP 0.0.0.0:40001 0.0.0.0:0 LISTENING 5904 
TCP 127.0.0.1:4000 0.0.0.0:0 LISTENING 47420 |
TCP    [::]:40001             [::]:0                 LISTENING       5904

Explanation:

| Line | Entry              | Meaning                                                                           |
|------|--------------------|-----------------------------------------------------------------------------------|
| 1    | TCP 0.0.0.0:40001  | Accepts connections to **this computer only**, on port 4001.                      |
| 1    | LISTENING          | The program is waiting for incoming connections.                                  |
| 1    | 5904               | The program’s process ID, which Windows uses to identify it.                      |
| 2    | TCP 127.0.0.1:4000 | A different program listens on port **40000** across all IPv4 network interfaces. |
| 2    | LISTENING          | That same program listens across IPv6 interfaces. Its process ID is `5904`.       |
| 2    | 47420              | The program’s process ID, which Windows uses to identify it.                      |
| 3    | TCP [::]:40001     | A different program listens on port **40001** across all IPv6 network interfaces. |
| 3    | LISTENING          | That same program listens across IPv4 interfaces. Its process ID is `5904`.       |
| 3    | 5904               | The program’s process ID, which Windows uses to identify it.                      |
