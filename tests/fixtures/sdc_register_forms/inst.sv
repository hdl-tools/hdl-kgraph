// #328: w (ca) crosses into q (cb), v (ca) into qv (cb). The instance w_reg
// is not an array, so w_reg[0] cannot name one of its elements; v_reg[1:0]
// is, so v_reg[0] and v_reg[1] name its elements, not the flop v.
module sub(input logic i, output logic o);
  assign o = i;
endmodule

module top(input logic ca, cb, input logic [3:0] d, output logic [3:0] q, output logic o, qv, output logic [1:0] p);
  logic [3:0] w;
  logic v;
  always_ff @(posedge ca) w <= d;
  always_ff @(posedge cb) q <= w;
  always_ff @(posedge ca) v <= d[1];
  always_ff @(posedge cb) qv <= v;
  sub w_reg(.i(d[0]), .o(o));
  sub v_reg[1:0](.i(d[1:0]), .o(p));
endmodule
