// #417: u_x_y_n reads as u_x/y_n and as u_x_y/n, both real; u_x_y_m only as
// u_x/y_m, and u_x_y_k as no net.
module xa(input logic ca, cb, d, output logic [1:0] q);
  logic y_n, y_m;
  always_ff @(posedge ca) begin y_n <= d; y_m <= ~d; end
  always_ff @(posedge cb) q <= {y_m, y_n};
endmodule
module xb(input logic ca, cb, d, output logic q);
  logic n;
  always_ff @(posedge ca) n <= d;
  always_ff @(posedge cb) q <= n;
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q, output logic r);
  xa u_x (.ca(ca), .cb(cb), .d(d[0]), .q(q));
  xb u_x_y (.ca(ca), .cb(cb), .d(d[1]), .q(r));
endmodule
