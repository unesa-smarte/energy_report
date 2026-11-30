from flask import Flask, render_template, jsonify, request
import socket

app = Flask(__name__)

# Konfigurasi Gateway IoT Surabaya
GATEWAY_IP = '192.168.1.222'
GATEWAY_PORT = 8800

def crc16(data: bytes) -> bytes:
    """Menghitung CRC16 Modbus RTU (Low Byte, High Byte)"""
    crc = 0xFFFF
    for pos in data:
        crc ^= pos
        for _ in range(8):
            if (crc & 1) != 0:
                crc >>= 1
                crc ^= 0xA001
            else:
                crc >>= 1
    return bytes([crc & 0xFF, (crc >> 8) & 0xFF])


# --- 1. FUNGSI BACA DATA SENSOR (FC 04) ---
def read_pzem_raw(slave_id=1):
    pdu = bytes([slave_id, 0x04, 0x00, 0x00, 0x00, 0x0A])
    request_frame = pdu + crc16(pdu)
    
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(2.5)
    
    try:
        s.connect((GATEWAY_IP, GATEWAY_PORT))
        s.sendall(request_frame)
        response = s.recv(25)
        
        if len(response) < 25 or crc16(response[:-2]) != response[-2:]:
            return None
            
        voltage = ((response[3] << 8) | response[4]) * 0.1
        current = (((response[7] << 8) | response[8]) << 16 | ((response[5] << 8) | response[6])) * 0.001
        power = (((response[11] << 8) | response[12]) << 16 | ((response[9] << 8) | response[10])) * 0.1
        energy = (((response[15] << 8) | response[16]) << 16 | ((response[13] << 8) | response[14]))
        frequency = ((response[17] << 8) | response[18]) * 0.1
        pf = ((response[19] << 8) | response[20]) * 0.01
        alarm = (response[21] << 8) | response[22]
        
        return {
            "slave_id": response[0],
            "voltage": round(voltage, 1),
            "current": round(current, 3),
            "power": round(power, 1),
            "energy": energy,
            "frequency": round(frequency, 1),
            "pf": round(pf, 2),
            "alarm": alarm
        }
    except:
        return None
    finally:
        s.close()


# --- 2. FUNGSI SCAN ID REVISI (Tembak F8 03 00 02 00 01) ---
# --- FUNGSI SCAN ID PERBAIKAN TOTAL (Index Byte Diperbaiki) ---
def scan_pzem_id_raw():
    # Mengirimkan: F8 03 00 02 00 01 + CRC (31 A3)
    pdu = bytes([0xF8, 0x03, 0x00, 0x02, 0x00, 0x01])
    request_frame = pdu + crc16(pdu)
    
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(2.0)
    
    try:
        s.connect((GATEWAY_IP, GATEWAY_PORT))
        s.sendall(request_frame)
        
        # Respon terminal: F8 03 02 00 0A A4 57 (Total 7 Bytes)
        response = s.recv(7)
        
        if len(response) < 7:
            return None
            
        if crc16(response[:-2]) != response[-2:]:
            print("Scan Error: CRC balasan tidak valid.")
            return None
            
        # KOREKSI UTAMA: 
        # response[3] adalah Data High (0x00)
        # response[4] adalah Data Low (0x0A atau 0x01) -> Ini lokasi ID yang benar!
        actual_id = response[4]
        return actual_id
    except Exception as e:
        print(f"Scan Socket Error: {e}")
        return None
    finally:
        s.close()

# --- 3. FUNGSI UBAH SLAVE ID (FC 06 ke Register 0x0002) ---
def change_slave_id_raw(current_id, new_id):
    if not (1 <= new_id <= 247):
        return False, "ID baru harus di antara 1 - 247"
        
    pdu = bytes([current_id, 0x06, 0x00, 0x02, 0x00, new_id])
    request_frame = pdu + crc16(pdu)
    
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(2.0)
    try:
        s.connect((GATEWAY_IP, GATEWAY_PORT))
        s.sendall(request_frame)
        response = s.recv(8)
        if len(response) == 8 and response[1] == 0x06:
            return True, f"Sukses! ID diubah menjadi {new_id}"
        return False, "Gagal mengubah ID."
    except Exception as e:
        return False, str(e)
    finally:
        s.close()


# --- 4. FUNGSI RESET ENERGY (FC 0x42) ---
def reset_energy_raw(slave_id):
    pdu = bytes([slave_id, 0x42])
    request_frame = pdu + crc16(pdu)
    
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(2.0)
    try:
        s.connect((GATEWAY_IP, GATEWAY_PORT))
        s.sendall(request_frame)
        response = s.recv(4)
        if len(response) == 4 and response[1] == 0x42:
            return True, "Energi (Wh) berhasil di-reset!"
        return False, "Gagal mereset energi."
    except Exception as e:
        return False, str(e)
    finally:
        s.close()


# --- ROUTE FLASK WEB ---
@app.route('/')
def index():
    return render_template('index.html')

@app.route('/api/read/<int:slave_id>')
def api_read(slave_id):
    data = read_pzem_raw(slave_id)
    if data:
        return jsonify({"status": "success", "data": data})
    return jsonify({"status": "error", "message": "Gagal membaca"}), 500

@app.route('/api/scan_id', methods=['GET'])
def api_scan_id():
    detected_id = scan_pzem_id_raw()
    if detected_id is not None:
        return jsonify({
            "status": "success", 
            "detected_id": detected_id
        })
    return jsonify({"status": "error", "message": "PZEM tidak merespon scan 0xF8"}), 500

@app.route('/api/change_id', methods=['POST'])
def api_change_id():
    req = request.get_json()
    success, msg = change_slave_id_raw(int(req['current_id']), int(req['new_id']))
    return jsonify({"status": "success" if success else "error", "message": msg})

@app.route('/api/reset_energy/<int:slave_id>', methods=['POST'])
def api_reset_energy(slave_id):
    success, msg = reset_energy_raw(slave_id)
    return jsonify({"status": "success" if success else "error", "message": msg})

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)