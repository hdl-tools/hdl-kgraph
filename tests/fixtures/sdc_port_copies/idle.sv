// #583: no crossing runs through what x_o is joined with: y_o is captured by
// the clock that launches it, z_i is driven by nothing.
module same(input logic ca, d, output logic q);
  always_ff @(posedge ca) q <= d;
endmodule

module buff(input logic d, output logic q);
  assign q = d;
endmodule

module top(input logic ca, cb, d1, d2, z_i, output logic x_o, y_o, q1, q2, q3, q4, q5);
  always_ff @(posedge ca) x_o <= d1;
  always_ff @(posedge ca) y_o <= d2;
  same u (.ca(ca), .d(x_o), .q(q1));
  same v (.ca(ca), .d(y_o), .q(q2));
  buff s (.d(x_o), .q(q3));
  buff t (.d(z_i), .q(q4));
  always_ff @(posedge cb) q5 <= x_o;
endmodule
