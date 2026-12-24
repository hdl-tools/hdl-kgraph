// Bit 0 of `en_q` crosses from `ca` to `cb` through two flops; bit 1 enables a
// clock gate (#625). Which clock the gate is of says whether one bit crosses.
module pmu(input logic ck, input logic [1:0] dv, output logic c_en, g_en);
  logic [1:0] en_q;
  always_ff @(posedge ck) en_q <= dv;
  assign c_en = en_q[0];
  assign g_en = en_q[1];
endmodule

module sy(input logic ck, input logic d, output logic q);
  logic m;
  always_ff @(posedge ck) begin m <= d; q <= m; end
endmodule

module cg(input logic ck, en, output logic g);
  logic l;
  always_latch if (!ck) l = en;
  assign g = ck & l;
endmodule

module cgw(input logic ck, en, output logic g);
  cg u (.ck(ck), .en(en), .g(g));
endmodule

module dv2(input logic ck, output logic o);
  always_ff @(posedge ck) o <= ~o;
endmodule

module top(input logic ca, cb, cc, d, e2, input logic [1:0] dv, output logic q, p);
  logic c_en, g_en, g, h;
  pmu u (.ck(ca), .dv(dv), .c_en(c_en), .g_en(g_en));
  sy y (.ck(cb), .d(c_en), .q(q));
  cg c (.ck(ca), .en(g_en), .g(g));
  always_ff @(posedge g) p <= d;
endmodule
