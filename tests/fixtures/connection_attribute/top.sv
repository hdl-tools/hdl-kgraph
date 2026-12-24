// #577: attributes in positional connection lists.
module cap (input logic c, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule

module blank (input logic x, c, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule

module top (input logic ca, cb, d, output logic q);
  logic a_q;
  logic [2:0] v;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge ca) v <= {3{d}};
  cap u (cb, (* k *) a_q, q);
endmodule
