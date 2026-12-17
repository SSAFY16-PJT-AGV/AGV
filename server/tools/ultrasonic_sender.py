"""Send ESP32 serial readings to an explicitly chosen simulated robot's topic.

Works with Jetson Python 3.6 and paho-mqtt 1.x. Does not command a robot.
"""
import argparse
import json
import os
import re
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--robot', required=True, help='explicit simulated ID, e.g. sim-r1')
    parser.add_argument('--device', default='/dev/ttyUSB0')
    parser.add_argument('--host', default=os.getenv('MQTT_HOST'), required=not bool(os.getenv('MQTT_HOST')))
    parser.add_argument('--port', type=int, default=int(os.getenv('MQTT_PORT', '1883')))
    args = parser.parse_args()
    if not re.match(r'\Asim-[A-Za-z0-9_-]{1,60}\Z', args.robot):
        parser.error('robot must be an explicit sim- ID')
    import serial
    import paho.mqtt.client as mqtt
    user, password, ca = (os.getenv('MQTT_USERNAME'), os.getenv('MQTT_PASSWORD'), os.getenv('MQTT_TLS_CA'))
    if (user or password) and not ca:
        parser.error('MQTT credentials require MQTT_TLS_CA')
    if password and not user:
        parser.error('MQTT_PASSWORD requires MQTT_USERNAME')
    client = mqtt.Client(client_id='ultrasonic-' + args.robot, clean_session=True)
    if ca:
        client.tls_set(ca_certs=ca)
    if user:
        client.username_pw_set(user, password)
    client.connect(args.host, args.port, 30)
    client.loop_start()
    try:
        with serial.Serial(args.device, 115200, timeout=2) as sensor:
            while True:
                raw = sensor.readline(64).decode('ascii', 'replace').strip()
                value = raw if raw and len(raw) <= 32 else 'UNKNOWN'
                info = client.publish('agv/{}/risk_sensor'.format(args.robot),
                                      json.dumps({'distance_cm': value}), qos=0, retain=False)
                if info.rc != mqtt.MQTT_ERR_SUCCESS:
                    print('MQTT unavailable; measurement dropped', flush=True)
                time.sleep(.05)
    except KeyboardInterrupt:
        pass
    finally:
        client.loop_stop()
        client.disconnect()


if __name__ == '__main__':
    main()
