// Selects that are copies and inversions of a tied net (#428).
module inv(input logic i, output logic o);
  assign o = ~i;
endmodule
// `s` picks the register of clock a.
module lane(input logic ca, cb, d, f, s, output logic q);
  logic a_q, y;
  always_ff @(posedge ca) a_q <= d;
  assign y = s ? a_q : f;
  always_ff @(posedge cb) q <= y;
endmodule
module top(input logic ca, cb, d, f, scan, other, output logic [11:0] q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;

  logic copy, twice, comb, gate, wired, anded, two, cond;
  logic [1:0] vec;
  assign copy = scan;
  wire inverted = ~scan;
  assign twice = !(inverted);
  always_comb comb = copy;
  not g_gate (gate, scan);
  inv u_inv (.i(scan), .o(wired));
  inv u_other (.i(other), .o(q[11]));
  assign anded = scan & other;
  assign vec = {other, scan};
  always_comb begin
    two = scan;
    two = two | other;
  end
  always_comb if (other) cond = scan; else cond = 1'b0;

  logic y0, y1, y2, y3, y4, y5, y6, y7, y8;
  assign y0 = copy ? a_q : f;
  assign y1 = inverted ? f : a_q;
  assign y2 = twice ? a_q : f;
  always_comb if (comb) y3 = a_q; else y3 = f;
  assign y4 = gate ? f : a_q;
  assign y5 = wired ? f : a_q;
  assign y6 = anded ? a_q : f;
  assign y7 = two ? a_q : f;
  assign y8 = cond ? a_q : f;
  always_ff @(posedge cb) q[8:0] <= {y8, y7, y6, y5, y4, y3, y2, y1, y0};

  // One module on two nets, of which one has the value.
  lane u_tied (.ca, .cb, .d, .f, .s(twice), .q(q[9]));
  lane u_free (.ca, .cb, .d, .f, .s(vec[1]), .q(q[10]));

  // A reset that the select takes from clock a in scan mode only.
  logic rst_q, rst_n, r_q;
  always_ff @(posedge ca) rst_q <= d;
  assign rst_n = inverted ? f : rst_q;
  always_ff @(posedge cb or negedge rst_n)
    if (!rst_n) r_q <= 1'b0;
    else r_q <= f;
endmodule
