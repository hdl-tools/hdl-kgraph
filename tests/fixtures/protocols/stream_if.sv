// #170 fixture: the same valid/ready bundle declared as an SV interface twice —
// once with modports (confirms the grouping and the per-view roles) and once
// without (name-only, directions unknown).
interface stream_if #(
    parameter int W = 8
) (
    input logic clk
);
  logic         tvalid;
  logic         tready;
  logic [W-1:0] tdata;

  modport source(output tvalid, tdata, input tready);
  modport sink(input tvalid, tdata, output tready);
endinterface

interface bare_stream_if;
  logic       tvalid;
  logic       tready;
  logic [7:0] tdata;
endinterface
