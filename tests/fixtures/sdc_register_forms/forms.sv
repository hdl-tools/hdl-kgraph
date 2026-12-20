// #328: a_q (ca, a vector) crosses into q (cb) through its data; r (ca)
// into qr (cb) through qr's asynchronous reset (also a reset-domain
// crossing); b_q (ca, one bit) into qr through its data.
module top(input logic ca, cb, rst_n, d1, input logic [3:0] d, output logic [3:0] q, output logic qr);
  logic [3:0] a_q;
  logic r;
  logic b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge ca) r <= d1;
  always_ff @(posedge ca) b_q <= d1;
  always_ff @(posedge cb or negedge rst_n) if (!rst_n) q <= '0; else q <= a_q;
  always_ff @(posedge cb or posedge r) if (r) qr <= 1'b0; else qr <= b_q;
endmodule
