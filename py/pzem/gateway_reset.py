import socket
import time
import sys

# === SESUAIKAN DENGAN IP & PORT GATEWAY BAPAK ===
GATEWAY_IP = "192.168.1.222"  
GATEWAY_PORT = 8800           

print("=======================================================")
# Meniru aksi tombol 'Connect' pada RealTerm
print(f"[1] Membuka koneksi TCP ke {GATEWAY_IP}:{GATEWAY_PORT}...")
try:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(1.5) # Beri waktu tunggu respons
    s.connect((GATEWAY_IP, GATEWAY_PORT))
    print("    -> Sesi TCP Terhubung!")
    
    print("[2] Menguras data hantu yang tertinggal di buffer...")
    # Paksa ke mode non-blocking agar tidak menggantung jika buffer sudah habis
    s.setblocking(False)
    
    total_byte = 0
    time.sleep(0.5) # Beri jeda 500ms agar Gateway sempat memuntahkan sisa data
    
    try:
        # Sedot data yang mengambang di port TCP tersebut
        sampah = s.recv(2048)
        if sampah:
            total_byte = len(sampah)
            print(f"    -> BERHASIL! Menyedot {total_byte} Byte data sisa.")
            print(f"    -> Data (HEX): {sampah.hex().upper()}")
        else:
            print("    -> Buffer ternyata kosong.")
    except BlockingIOError:
        print("    -> Tidak ada data mengambang di buffer saat ini.")
        
    print("[3] Menutup koneksi (Memaksa Gateway Reset Sesi)...")
    s.setblocking(True)
    s.close()
    print("=======================================================")
    print("[STATUS] Sukses! Skrip berhenti berjalan.")
    
except Exception as e:
    print(f"[ERROR] Gagal mengoneksikan pancingan: {e}")

sys.exit() # Skrip langsung mati total setelah sekali eksekusi