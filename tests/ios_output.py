"""`show` output in the layout Cisco IOS / IOS XE prints it. Names and addresses are made up."""
VERSION = """Cisco IOS XE Software, Version 16.12.04
Cisco IOS Software [Gibraltar], Catalyst L3 Switch Software (CAT9K_IOSXE), Version 16.12.4, RELEASE SOFTWARE (fc5)
Technical Support: http://www.cisco.com/techsupport

SW1 uptime is 1 year, 5 weeks, 2 days, 3 hours, 10 minutes
Uptime for this control processor is 1 year, 5 weeks, 2 days, 3 hours, 12 minutes
"""
UPTIME = 365 * 86400 + 37 * 86400 + 3 * 3600 + 600


def interface(name, state="up", proto="up", why="connected", descr="", bw=1000000, octets=(1000, 2000), errors=0, crc=0):
    d = f"  Description: {descr}\n" if descr else ""
    return f"""{name} is {state}, line protocol is {proto} ({why}) 
  Hardware is Gigabit Ethernet, address is 0050.56cc.0001 (bia 0050.56cc.0001)
{d}  MTU 1500 bytes, BW {bw} Kbit/sec, DLY 10 usec, 
     reliability 255/255, txload 1/255, rxload 1/255
  Encapsulation ARPA, loopback not set
  Keepalive set (10 sec)
  {'Full-duplex, 1000Mb/s' if proto == 'up' else 'Auto-duplex, Auto-speed'}, media type is 10/100/1000BaseTX
  Last input 00:00:01, output 00:00:00, output hang never
  Input queue: 0/2000/7/0 (size/max/drops/flushes); Total output drops: 42
  5 minute input rate 3000 bits/sec, 4 packets/sec
     500 packets input, {octets[0]} bytes, 0 no buffer
     Received 300 broadcasts (250 multicasts)
     0 runts, 0 giants, 0 throttles 
     {errors} input errors, {crc} CRC, 0 frame, 0 overrun, 0 ignored
     900 packets output, {octets[1]} bytes, 0 underruns
     Output 5 broadcasts (0 multicasts)
     0 output errors, 0 collisions, 1 interface resets
"""


def interfaces(uplink=("up", "up", "connected"), octets=(1000, 2000), crc=0):
    return (interface("Vlan1", "administratively down", "down", "x").replace(" (x)", "")
            + interface("GigabitEthernet0/0", "administratively down", "down", "disabled")
            + interface("GigabitEthernet1/0/1", descr="connected 99 trunk", octets=octets)
            + interface("GigabitEthernet1/0/2", "down", "down", "notconnect", octets=(0, 0))
            + interface("GigabitEthernet1/0/3", "down", "down", "err-disabled")
            + interface("TenGigabitEthernet1/1/1", *uplink, descr="UPLINK to CORE", bw=10000000, octets=octets,
                        errors=crc, crc=crc)
            + interface("Port-channel1", bw=20000000))


STATUS = """
Port         Name               Status       Vlan       Duplex  Speed Type
Gi1/0/1      connected 99 trunk connected    10         a-full a-1000 10/100/1000BaseTX
Gi1/0/2                         notconnect   20           auto   auto 10/100/1000BaseTX
Gi1/0/3                         err-disabled 30           auto   auto 10/100/1000BaseTX
Te1/1/1      UPLINK to CORE     connected    trunk        full    10G SFP-10GBase-SR
Po1                             connected    routed     a-full  a-10G N/A
"""
ERRDISABLED = """
Port         Name               Status       Reason               Err-disabled Vlans
Gi1/0/3                         err-disabled bpduguard
"""
CDP = """-------------------------
Device ID: CORE.corp.local
Entry address(es): 
  IP address: 192.0.2.1
Platform: cisco C9500-24Y4C,  Capabilities: Router Switch IGMP 
Interface: TenGigabitEthernet1/1/1,  Port ID (outgoing port): TenGigabitEthernet1/0/1
Holdtime : 155 sec

Total cdp entries displayed : 1
"""
POE = """Module   Available     Used     Remaining
          (Watts)     (Watts)    (Watts)
------   ---------   --------   ---------
1           740.0       30.8       709.2
2           740.0        0.0       740.0
Interface Admin  Oper       Power   Device              Class Max
                            (Watts)                            
--------- ------ ---------- ------- ------------------- ----- ----
Gi1/0/1   auto   on         15.4    IP Phone 8841       4     30.0 
Gi1/0/2   auto   off        0.0     n/a                 n/a   30.0 
"""
CPU = "CPU utilization for five seconds: 12%/0%; one minute: 11%; five minutes: 10%\n"
MEMORY = """Processor Pool Total: 1000 Used: 400 Free: 600
 lsmpi_io Pool Total: 1000 Used: 500 Free: 500

 PID TTY  Allocated      Freed    Holding    Getbufs    Retbufs Process
   0   0  300 10 290 0 0 *Init*
"""
ENV_9300 = """Switch FAN Speed State Airflow direction
---------------------------------------------------
  1   1   5600   OK     Front to Back
FAN PS-1 is OK
FAN PS-2 is NOT PRESENT
Sensor                  Switch   State   Reading       Range(min-max)
SYSTEM INLET              1       GREEN   25 Celsius       0 - 56
SYSTEM HOTSPOT            1       YELLOW  98 Celsius       0 - 125
SW  PID                 Serial#     Status           Sys Pwr  PoE Pwr  Watts
--  ------------------  ----------  ---------------  -------  -------  -----
1A  PWR-C1-715WAC       ABC1234     OK               Good     Good     715  
1B  PWR-C1-715WAC       ABC1235     No Input Power   Bad      Bad      715  
2A  Not Present
"""
ENV_2960 = """FAN is OK
TEMPERATURE is OK
Temperature Value: 33 Degree Celsius
Temperature State: GREEN
Yellow Threshold : 56 Degree Celsius
Red Threshold    : 66 Degree Celsius
"""
OPTICS = """If device is externally calibrated, only calibrated values are printed.
                                             Optical   Optical
           Temperature  Voltage  Current     Tx Power  Rx Power
Port       (Celsius)    (Volts)  (mA)        (dBm)     (dBm)
---------  -----------  -------  --------    --------  --------
Te1/1/1      32.6       3.28       6.5       -2.4      -3.1   
"""


def cli(**kw):
    return {"show version": VERSION, "show interfaces": interfaces(**kw), "show interfaces status": STATUS,
            "show interfaces status err-disabled": ERRDISABLED, "show cdp neighbors detail": CDP,
            "show power inline": POE, "show processes cpu": CPU, "show processes memory": MEMORY,
            "show environment all": ENV_9300, "show interfaces transceiver": OPTICS}
