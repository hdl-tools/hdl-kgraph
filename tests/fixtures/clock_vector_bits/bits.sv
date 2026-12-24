// #661: clock pins on bits of a vector. Each module is a top of its own; `a` goes
// from the flop of one bit to that of another.
typedef struct packed {logic x; logic z;} pair_t;

module port_bits(input logic [1:0] ck, input logic d, output logic b);
  logic a;
  always_ff @(posedge ck[0]) a <= d;
  always_ff @(posedge ck[1]) b <= a;
endmodule

module concat(input logic ca, cb, d, output logic b);
  logic [1:0] ck;
  logic a;
  assign ck = {cb, ca};
  always_ff @(posedge ck[0]) a <= d;
  always_ff @(posedge ck[1]) b <= a;
endmodule

module rising(input logic ca, cb, d, output logic b);
  logic [0:1] ck;
  logic a;
  assign ck = {cb, ca};
  always_ff @(posedge ck[1]) a <= d;  // ca
  always_ff @(posedge ca) b <= a;     // the same clock
endmodule

module one_by_one(input logic ca, cb, d, output logic b);
  logic [1:0] ck;
  logic a;
  assign ck[0] = ca;
  assign ck[1] = cb;
  always_ff @(posedge ck[0]) a <= d;
  always_ff @(posedge ck[1]) b <= a;
endmodule

module one_source(input logic ca, d, output logic b);
  logic [1:0] ck;
  logic a;
  assign ck = {ca, ca};
  always_ff @(posedge ck[0]) a <= d;
  always_ff @(posedge ck[1]) b <= a;
endmodule

module repeated(input logic ca, d, output logic b);
  logic [3:0] ck;
  logic a;
  assign ck = {4{ca}};
  always_ff @(posedge ck[0]) a <= d;
  always_ff @(posedge ck[3]) b <= a;
endmodule

module members(input logic ca, cb, d, output logic b);
  pair_t ck;
  logic a;
  assign ck.x = ca;
  assign ck.z = cb;
  always_ff @(posedge ck.x) a <= d;
  always_ff @(posedge ck.z) b <= a;
endmodule

module black_box(input logic ci, d, output logic b);
  logic [1:0] ck;
  logic a;
  pll u_pll(.i(ci), .o(ck));  // not in the design
  always_ff @(posedge ck[0]) a <= d;
  always_ff @(posedge ck[1]) b <= a;
endmodule

module divided(input logic ci, d, output logic b);
  logic [1:0] ck;
  logic a;
  always_ff @(posedge ci) ck <= ck + 2'd1;
  always_ff @(posedge ck[0]) a <= d;
  always_ff @(posedge ck[1]) b <= a;
endmodule

module synced(input logic [1:0] ck, input logic d, output logic b);
  logic a, s;
  always_ff @(posedge ck[0]) a <= d;
  always_ff @(posedge ck[1]) begin
    s <= a;
    b <= s;
  end
endmodule

module whole_net(input logic [1:0] ck, input logic d, output logic b);
  logic a;
  always_ff @(posedge ck) a <= d;  // its lowest bit
  always_ff @(posedge ck[0]) b <= a;
endmodule

module reset_bits(input logic [1:0] ck, input logic d, rn, output logic b);
  logic r;
  always_ff @(posedge ck[0]) r <= rn;
  always_ff @(posedge ck[1] or negedge r) if (!r) b <= 1'b0; else b <= d;
endmodule
