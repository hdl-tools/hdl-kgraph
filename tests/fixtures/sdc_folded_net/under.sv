// #417: under h, u_x_y_n is the y_n of u_x or the n of u_x_y; another module
// has a net of that very name.
module xa(input logic ca, d, output logic y_n);
  always_ff @(posedge ca) y_n <= d;
endmodule
module xb(input logic ca, d, output logic n);
  always_ff @(posedge ca) n <= d;
endmodule
module mid(input logic ca, cb, d, output logic q);
  logic e, f;
  xa u_x (.ca(ca), .d(d), .y_n(e));
  xb u_x_y (.ca(ca), .d(d), .n(f));
  always_ff @(posedge cb) q <= e ^ f;
endmodule
module other(input logic ca, cb, d, output logic q);
  logic u_x_y_n;
  always_ff @(posedge ca) u_x_y_n <= d;
  always_ff @(posedge cb) q <= u_x_y_n;
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  mid h (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  other o (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
endmodule
