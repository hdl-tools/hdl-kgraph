// An index of a hierarchical name says which element is meant (#727).
module top #(parameter K = 1) (input logic ca, cb, x, output logic [9:0] q);
  logic [1:0] k;
  assign k = {cb, ca};

  bif i[2]();
  always_ff @(posedge ca) i[0].d <= x;
  always_ff @(posedge cb) i[K].d <= x;
  always_ff @(posedge cb) q[0] <= i[1].d;  // the same clock
  always_ff @(posedge ca) q[1] <= i[K].d;  // cb -> ca

  for (genvar j = 0; j < 2; j++) begin : g
    logic r;
    leaf u(.c(k[j]), .d(x));
    rx v(.b(i[j]), .c(k[j]), .q(q[j + 2]));  // the same clock, each
  end
  always_ff @(posedge ca) g[0].r <= x;
  always_ff @(posedge cb) g[1].r <= x;
  always_ff @(posedge cb) q[4] <= g[1].r;  // the same clock
  always_ff @(posedge cb) q[5] <= g[0].r;  // ca -> cb
  always_ff @(posedge cb) q[6] <= g[1].u.a_q;  // the same clock
  always_ff @(posedge cb) q[7] <= g[1 - K].u.a_q;  // ca -> cb

  bif w[2]();
  always_ff @(posedge ca) w[0].d <= x;
  for (genvar j = 0; j < 2; j++) begin : h
    always_ff @(posedge cb) q[j + 8] <= w[j].d;  // any element: ca -> cb
  end
endmodule
