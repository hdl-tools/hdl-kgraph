`include "unit.svh"
logic of_unit;

module unit_writer (input logic c, d);
  always_ff @(posedge c) begin
    of_unit <= d;
    $unit::from_header <= d;
  end
endmodule

module unit_reader (input logic c, output logic q, p);
  always_ff @(posedge c) begin
    q <= of_unit;
    p <= from_header;
  end
endmodule

module unit_top (input logic ca, cb, d, output logic q, p);
  unit_writer u_w (.c(ca), .d);
  unit_reader u_r (.c(cb), .q, .p);
endmodule
