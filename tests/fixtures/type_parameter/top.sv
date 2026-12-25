module top (input logic ca, cb, input logic [7:0] d, output logic q, r, t);
  typedef logic bit_t;
  logic [7:0] a_q, b_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge ca) b_q <= d;
  el #(logic, 3) u (.c(cb), .d(a_q), .q(q));
  el3 #(bit_t, logic [3:0], 1, 2) v (.c(cb), .d(b_q), .q(r));
  el3 #(logic, logic, 1, 2) w (.c(cb), .d(b_q), .q(t));
endmodule
